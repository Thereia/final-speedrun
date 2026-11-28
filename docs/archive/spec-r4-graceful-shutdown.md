# R4 施工单 v3：优雅关停（在既有 `shutdown()` 上做增量）

> 2026-11-26。上游：`docs/archive/plan-task-reliability.md` 横切段、`AGENTS.md` 契约第 7 条、审计 #10。
> v1 两处硬错已修；v2 经评审后再修三处：**uvicorn 的宽限期管不到我们的 drain**、**第二次取消会打断终态写入**、**一条伪验收**。

---

## 0. 一句话

**`worker.shutdown()` 是唯一入口，R4 只加三个约束：等待有上限、取消时写终态（且这段不可被打断）、进程级宽限期由启动脚本给。不新增第二条关停路径。**

---

## 1. 现状（以 `ff30106` 为准，已核实）

| 位置 | 现状 |
|---|---|
| `workers/quiz_generation_worker.py:786` `shutdown()` | 停认领 → cancel 所有 `_jobs` → `await asyncio.gather(*_jobs)`（**无上限**）→ `clear()` → `expire_leases(owner)` |
| 同上 `:285` `_run_pipeline` | 只有 `except LeaseLost` / `except Exception`；**没有 `except CancelledError`**，取消时什么都不写 |
| 同上 `:254` `_pipeline` | 有 `finally`，只做 `_leased.pop` |
| `services/quiz_set_service.py:659` `finish()` | 一次读 + 一次条件写（同一事务），终态由 `quiz_set_terminal_status(COUNT, requested)` 推导（completed/partial/failed），`lease_token` 必填 |
| 同上 `:572` `expire_leases()` | 只置租约过期，不写终态；docstring 明说「收尾由 R4 负责」 |
| `main.py:64–82` | `worker_task.cancel()` → `worker.shutdown()` → `drain_background_writes()` → `close_db()`。顺序已对 |

**结论**：缺的是「等待有上限」「取消时写终态且这段不被打断」「启动脚本给够进程级时间」。

---

## 2. 三处改动

### c1：管线接住取消，写终态，且这段不可被打断

`_run_pipeline` 增加 `except asyncio.CancelledError`（位置在 `except LeaseLost` 之前，只为可读性）：

```
except asyncio.CancelledError:
    with contextlib.suppress(Exception):
        await asyncio.shield(self._finish_cancelled(set_id, token))
    logger.warning("quiz_set_cancelled", set_id=..., generated=..., requested=...)
    raise
```

要点：

1. `_finish_cancelled` 内部调 `finish(set_id, lease_token=token, error_message="服务关停，生成已中断")`；`LeaseLost` 与返回 `False` 只记日志、不抛。
2. **必须用 `asyncio.shield` 包住**：`finish` 是「读一次 + 写一次」两次数据库往返，第二次 `cancel()` 若落在中间会让事务回滚、卡留在 `running`，而 `suppress` 又吞掉异常。`shield` 让内层任务继续跑完，外层照常抛取消。
3. 终态**不新造状态**：有产物 → `partial`，0 产物 → `failed`（`quiz_set_terminal_status` 只有这三个）。`interrupted` 在 R2 只有一个来路（回收到顶），不要在取消路径上用。
4. **0 产物 → `failed` 会触发下次启动的自动重试一次**。这是**有意的取舍**：部署重启希望自动恢复；代价是可能白烧一次额度。写进注释，别当显然。
5. 收尾后 `raise`（不吞取消）。

### c2：`shutdown()` 的等待加上限

- cancel 之后改 `jobs, pending = await asyncio.wait(self._jobs, timeout=10)`
- `pending` 里的：记 `quiz_worker_shutdown_forced`（带 `set_id`），**不再二次取消**。理由写对：二次取消既帮不上忙（它们要么在 shield 里写终态、要么卡在不可取消的线程调用里），又会打断正在写的终态
- 然后 `clear()`、`expire_leases()`（顺序不变；`expire` 必须最后且早于 `close_db`）
- 记 `quiz_worker_shutdown_drained`：`drained` / `forced` / 耗时

**已知代价（写进注释）**：卡在不可取消同步调用里的任务，10 秒后租约已被置过期；它醒来再写库会拿到 0 行抛 `LeaseLost`，被现有 `except LeaseLost` 接住、只记日志，不会写脏数据。

### c3：进程级宽限期（**不是** uvicorn 的 `--timeout-graceful-shutdown`）

**纠正 v2 的理解**：uvicorn 的 `timeout_graceful_shutdown` 只 `await` 它自己登记在 `server_state.tasks` 里的 **HTTP 请求任务**；应用层 `asyncio.create_task` 起的后台任务**没有任何 API 能登记进去**。我们的 drain 跑在 lifespan 的 `yield` 之后，**不受它保护**。所以 15 秒这个参数和我们的 10 秒是两条互不相干的时间线。

真正约束 drain 能跑完的是**拉起进程的人**：

- `scripts/dev.ps1`：现在 `Wait-Process` 之后直接 `-Force`，等于不给 drain 时间。改成「先发关闭信号 → 最多等 15 秒 → 仍在才 `-Force`」
- 文档里补一句：手动 `Ctrl+C` 时进程会自己等最多 10 秒再退出，属正常
- IDE 里直接跑 `main()` 的（`main.py:137–142`，写死 `reload=True`）：注明这种启动方式拿不到脚本级宽限期，关停可能被 IDE 直接掐断

`--timeout-graceful-shutdown` 可以顺手加（对 HTTP 请求有好处），但**不许把它当成 drain 的保护伞**。

---

## 3. 验收

| 用例 | 断言 | 改前 |
|---|---|---|
| 取消写终态（有产物） | 跑到 2/5 时 cancel → `status=partial`、`error_message` 含"服务关停" | 停在 `running`（红） |
| 取消写终态（无产物） | 未出题就 cancel → `status=failed`、`error_message` 含"服务关停" | 停在 `running`（红） |
| 取消期间再取消一次 | 在 `finish` 写入途中再 `cancel()` → 终态**仍然写入**（shield 生效），无未捕获异常 | 终态丢失（红） |
| drain 有上限 | 一条不响应取消的管线 → `shutdown()` 在 ~10 秒内返回、`forced=1`、租约已过期 | 永不返回（红） |
| drain 正常路径 | 三条正常管线 → 返回后库里无 `running`，`drained=3` | 关停不等在途（红） |
| 收尾后过期 | cancel 写完终态、`expire_leases` 之后 → 卡是终态且租约已过期（下次启动不会误回收） | — |
| 不回归 | 两套测试全绿（385 / 158） | — |

**删掉 v2 的「`await task` 抛 `CancelledError`」**：c2 用 `asyncio.wait`，根本不检查任务是否被取消，这条测的是一条已放弃的路径（伪验收）。

**真进程实验**：起服务（8016）+ 一条不返回的替身 → 发 SIGINT → 进程 ~10 秒内退出、库无 `running`、日志有 drain 与 forced 两条。Windows 上注意 venv 的 `python.exe` 是 shim。

---

## 4. 边界

- 不新增关停路径；`main.py` 的调用顺序不动
- 不改收敛周期、不改 `expire_leases` 语义
- 不碰 S1 范围（`parsers/`、`ingestion.py`、`Chunk`/`DocumentFile`）
- 不改前端、不新增依赖
