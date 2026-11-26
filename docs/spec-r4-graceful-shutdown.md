# R4 施工单 v2：优雅关停（在既有 `shutdown()` 上做增量）

> 2026-11-26。上游：`docs/plan-task-reliability.md` 横切段、`AGENTS.md` 契约第 7 条、审计 #10。
> v1 的两处硬错已修：**0 产物不是 `interrupted`**（`quiz_set_terminal_status` 只有 completed/partial/failed）、**`_run_pipeline` 里没有 `finally`**。

---

## 0. 一句话

**R2 的 `shutdown()` 是唯一入口，R4 只给它加三个约束：等待有上限、取消时写终态、宽限期显式设。不新增第二条关停路径。**

---

## 1. 现状（已核实，行号以 `edc9fe2` 为准）

| 位置 | 现状 |
|---|---|
| `services/quiz_set_service.py` `shutdown` 相关：`expire_leases(owner)`（:572） | 把本进程持有的租约置到过去，**不写终态**；docstring 明说「收尾由 R4 的取消路径负责」 |
| `workers/quiz_generation_worker.py` `shutdown()`（:786） | 停认领 → `cancel()` 所有 `_jobs` → `await asyncio.gather(*_jobs)`（**无上限**）→ 清集合 → `expire_leases` |
| 同上 `_run_pipeline`（:285） | 只有 `except LeaseLost` 与 `except Exception`；**没有 `except CancelledError`**（它继承 `BaseException`，抓不到），所以取消时什么都不写 |
| 同上 `_fail_quietly`（:506） | 走 `finish()` 的推导，不是写死 `failed` |
| `services/quiz_set_service.py` `finish()`（:659） | 按 `quiz_set_terminal_status(COUNT, requested)` 定终态（completed / partial / failed），**状态由计数推导，调用方不能指定** |
| `main.py`（:64–82） | `worker_task.cancel()` → `worker.shutdown()` → `drain_background_writes()` → `close_db()`。顺序已经对 |

**结论**：drain 已经存在，缺的是「等待有上限」和「取消时写终态」；另加一条启动参数。

---

## 2. 三处改动

### c1：管线接住取消并写终态（核心）

`_run_pipeline` 增加一个分支，位置在 `except LeaseLost` 之前（顺序不影响匹配，只影响可读性）：

- 捕获 `asyncio.CancelledError`
- 调 `finish(set_id, lease_token=token, error_message="服务关停，生成已中断")`
  - **不要新造状态**：终态由 `quiz_set_terminal_status` 推导（有产物 → `partial`，0 产物 → `failed`）
  - 理由：`interrupted` 在 R2 里只有一个来路（回收次数到顶），取消不是那个来路；而且 0 产物落 `failed` 能让下次启动自动重试一次，这对"部署重启"是想要的行为
- 写终态要**防第二次取消**：用 `contextlib.suppress` 包住，并且 `finish` 抛 `LeaseLost`/返回 `False` 都只记日志，不抛
- 收尾后**重新抛出** `raise`（吞掉会让 asyncio 以为任务正常结束）
- 记一条 `quiz_set_cancelled`（`set_id` / `generated` / `requested`）

**不做**：不在 `_fail_quietly` 里加取消分支——取消不该走"崩溃"语义。

### c2：`shutdown()` 的等待加上限

- 取消之后：`await asyncio.wait(jobs, timeout=10)`（不是 `gather` 无限等）
- 超时仍未结束的：记 `quiz_worker_shutdown_forced`（带 `set_id` 列表），**不再二次取消**（它们已被取消过，二次取消只会打断收尾）
- 然后再 `clear()` + `expire_leases`（顺序不变，`expire` 必须在最后，且要在 `close_db` 之前）
- 记一条 `quiz_worker_shutdown_drained`：`drained` 数、`forced` 数、耗时

### c3：宽限期显式设

- 服务启动处（`scripts/dev.ps1` 与文档里的启动命令）统一加 `--timeout-graceful-shutdown 15`
- 15 秒 > 10 秒的 drain 上限：应用先放弃，uvicorn 的强杀在后。反过来会让 uvicorn 先杀，终态写不进去

---

## 3. 验收

| 用例 | 断言 | 改前 |
|---|---|---|
| 取消写终态（有产物） | 起一条管线写到 2/5 时 `cancel()` → 库里 `status=partial`、`error_message` 含"服务关停" | 停在 `running`（红） |
| 取消写终态（无产物） | 还没出题就 `cancel()` → `status=failed`、`error_message` 含"服务关停" | 停在 `running`（红） |
| 不吞取消 | `await task` 抛 `CancelledError` | — |
| drain 有上限 | 一条不响应取消的管线 → `shutdown()` 在 ~10 秒内返回，`forced=1`，租约已过期 | 永远不返回（红） |
| drain 正常路径 | 三条正常管线 → `shutdown()` 返回后库里无 `running`，`drained=3` | 关停不等在途（红） |
| 第二次取消不炸 | 在 `finish` 写入期间再 `cancel()` 一次 → 不抛未捕获异常，日志有记录 | — |
| 不回归 | 两套测试全绿（385 / 158） | — |

**真进程实验**：起服务（8016）+ 一条不返回的替身 → `SIGINT` → 进程在 ~10 秒内退出、库无 `running`、日志两条。Windows 上注意 venv 的 `python.exe` 是 shim。

---

## 4. 边界

- 不新增关停路径：`worker.shutdown()` 仍是唯一入口，`main.py` 的调用顺序不动
- 不改收敛周期、不改 `expire_leases` 的语义
- 不碰 S1 的范围（`parsers/`、`ingestion.py`、`Chunk`/`DocumentFile`）
- 不改前端、不新增依赖
