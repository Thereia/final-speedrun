# R4 施工单：优雅关停（取消时写终态 + 在途 drain）

> 2026-11-26。上游：`docs/plan-task-reliability.md` §2 横切；契约第 7 条（`AGENTS.md`）；审计 #10。
> 前置：R2（租约/心跳/收敛）、R3（槽位/终态按行数）已合并。

---

## 1. 现状两个洞

1. **`CancelledError` 不继承 `Exception`**：管线里的 `except Exception` 抓不到取消，收尾逻辑不跑，卡片停在 `running`。
2. **`asyncio.create_task` 在 uvicorn 默认配置下既不被等待也不被取消**：`--timeout-graceful-shutdown` 默认 `None`（永不超时），而应用层没有登记入口。`main.py` 关停时只 cancel 轮询器，**不 drain 在途管线**。

结果：`Ctrl+C` 时正在跑的卡停在 `running`，要等 60 秒租约过期 + 下一次启动的收敛才有人收。

---

## 2. 目标

**关停时，在途任务要么写完终态，要么被标记为「已中断」，不允许停在 `running`。**

---

## 3. 要改的地方

### c1：管线接住取消
`backend/workers/quiz_generation_worker.py` 的管线函数：
- 单独 `except asyncio.CancelledError`（不能靠 `except Exception`）
- 取消路径写成 `interrupted`（复用 R3 的「按行数定终态」：有产物就是 `partial`，0 产物就是 `interrupted`？——**按现有 `_fail_quietly` 的语义走，不要新造第三种**）
- 写终态用同一个带令牌的条件写；写不进去（已经丢租约）就静默退出，**不要在取消路径上再抛**
- 收尾完成后**重新抛出 `CancelledError`**（吞掉会让 asyncio 以为任务正常结束）

### c2：在途登记与 drain
- `main.py` 的 lifespan：关停时
  1. 停止认领（置 `worker.running = False`）
  2. 取消在途任务
  3. **等它们到终态，最多 10 秒**
  4. 仍未结束的：把 `lease_expires_at` 显式置为过去（让下次启动立刻接手）
  5. 关闭数据库/Redis
- 顺序不能颠倒：先 drain 再关连接，否则终态写不进去
- `--timeout-graceful-shutdown` 显式设一个有限值（建议 15 秒，比 drain 的 10 秒略长）

### c3：可观测
- 关停时记一条 `quiz_worker_shutdown_drained`（`drained` / `cancelled` 数量、耗时）
- 有任务没 drain 成功的，记 `quiz_worker_shutdown_forced`（含 `set_id`）

---

## 4. 验收

| 用例 | 断言 |
|---|---|
| 取消写终态 | 用「永远不返回」的替身起一条管线 → `task.cancel()` → 卡片状态是 `interrupted`（或 `partial`，有产物时），`error_message` 写明中断 |
| 不吞取消 | 取消后 `await task` 必须抛 `CancelledError`，不是正常返回 |
| drain 生效 | 三条在途管线，`shutdown()` 等待它们写完终态，返回后库里没有 `running` |
| 超时强杀 | 让一条管线无视取消 → drain 等满 10 秒后放弃，该卡的租约被置为过期（断言 `lease_expires_at < now()`） |
| 日志 | `quiz_worker_shutdown_drained` 出现，数量正确 |
| 不回归 | 两套测试全绿（355 / 155） |

**改前红**：取消写终态、drain 生效这两条，在改前必须跑红（现状会停在 `running`）。

---

## 5. 边界

- 不做 R5（批量维护）、不改出题逻辑、不改前端
- 不碰 S1 的范围（`parsers/`、`ingestion.py`、`Chunk`/`DocumentFile`）
- 不新增依赖
- 不改收敛循环的周期与参数
