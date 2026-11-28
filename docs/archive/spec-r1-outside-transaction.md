# R1 施工单（v2，已并入评审）：外部调用出事务 + 统一调用边界

> 状态：**待执行**。2026-11-26。上游方案 `docs/archive/plan-task-reliability.md` §2（I2 + L1）；评审 `review` 已并入。
> 本单只做 R1，不碰 R2–R5（租约、收敛、slot、关停、维护脚本）。

---

## 1. 目标

**调 LLM / embedding 不再占用数据库连接、不再阻塞事件循环、不再静默丢数据。**

---

## 2. 现状证据（行号已核实）

| # | 位置 | 现象 |
|---|---|---|
| 1 | `services/quiz_generation_service.py:1170–1397` | `async with self._session()` 从入口开到 commit，中间是 LLM（`:1180`）、GLM（`:1196`），重试 3 轮。**连接池 `database_pool_size=20` + `database_max_overflow=10`**，点 20 个出题即占满静态池 |
| 2 | `parsers/embedding.py:27–48` | `embed_batch` 零重试、零退避、**不校验返回条数**；`embed_text`（单条）同样零重试 |
| 3 | `parsers/ingestion.py:127` | `zip(parsed.chunks, embeddings)` 少返即**静默丢尾块**，而 `:151` 返回的 `chunk_count` 仍是全量 |
| 4 | `parsers/ingestion.py:107`、`:172`（检索用 `embed_text`） | embedding 是**同步 SDK 调用**，在协程里直接跑，阻塞事件循环。已有 `to_thread` 先例：`nodes.py:396`、`:596` |
| 5 | `llm/chat.py:69–117` | ChatClient 有 `max_retries=2` + `CHAT_TIMEOUT`，但无绝对 deadline |
| 6 | `services/quiz_generation_service.py:1322` | `_verify_difficulty_by_glm` **裸调 SDK**，绕过 ChatClient 的重试与统一边界 |

---

## 3. 改动清单（4 个提交）

### c1：新增 `backend/llm/policy.py`（外部调用边界）

一个薄包装，**只重试"一次外部调用"**，不包装业务函数。

职责（最终版，评审删掉了 `on_attempt` 钩子——为不存在的需求留接口是过度设计）：

1. **绝对 deadline**：调用方传 `deadline_at`，值域是 **`time.monotonic()`**（单调时钟，不受 NTP 回拨影响）。实现里用注释与命名钉死"禁止与墙钟混算"。每次调用前检查剩余；**退避 sleep 前也要检查**，剩余不够就直接抛，不许先睡 3 秒再抛。
2. **错误分类**（一个函数，全项目复用）：重试 = 连接错误 / 超时 / 429 / 5xx；不重试 = 其余 4xx。
3. **退避**：指数 + jitter，最多 3 次。
4. **形状校验**：调用方可传 `validate(result)`（embedding 用它断言条数）。
5. **统一异常出口**：新增 `UpstreamError(AppException)`（映射 503），"重试耗尽 / 不可重试"一律转成它，**不允许 SDK 异常族穿透到业务层**。`DeadlineExceeded` 作为它的子类或独立类型（二选一，实现时定，但对外必须是一种可读异常）。

**不做**：不包装业务函数、不做通用降级、不引入新依赖。

### c2：出题管线把 LLM 移出事务

`generate_quiz_with_verification`（`:1170` 起）

**改前**：`open session → 确认套卡 → loop{ LLM → GLM → _save_quiz(session) } → commit`

**改后**：

```
open session → 确认套卡存在 → close
loop {
    LLM（无 session）
    GLM（无 session）
    _save_quiz：自己开短事务 → 确认套卡仍存在 → 查重 → INSERT → commit → close
}
```

要点（含评审修正）：

- `_save_quiz` 改成**自己开短会话**，不再接收外部 `session`；"确认存在 + 查重 + 插入"在**同一个短事务**里（分成两个短事务会把竞态窗口拉大）。
- **外键违例转人话**：短事务里捕 `IntegrityError`，识别到 `set_id` 外键违例 → `raise NotFoundException("试题集不存在")`。注意：现状抛的是 `IntegrityError` 被包成 `ValidationError`，**不是** `AttributeError`（初版施工单这条描述是错的）。
- **`NotFoundException` 不进重试循环**：在 `generate_quiz_with_verification` 里单独 catch 直接 re-raise——套卡删了重试三次没有意义。
- **最小幂等防护（评审新增，本单内必须做）**：`_save_quiz` 短事务里先按 `(set_id, question)` 查一次；命中就**不插入、直接返回已有那题的 id**。理由：现状的防重是 `avoid_questions` 塞 prompt 的**软约束**（`worker:217`），R1 让事务变短、并发度上升，软约束失效概率会**上升**——这是 R1 引入的回归，不能甩给 R3。真正的硬约束（slot 唯一）在 R3。
- LLM 重试次数与语义（3 次、`verified != difficulty` 即重试）**不变**；只有错误信息允许改（上面那条）。初版"错误信息一个字不改"是自相矛盾的，已撤掉。

### c3：embedding 与检索

1. `embed_batch` 与 `embed_text` **都**走 `call_with_policy`（评审指出：只包 batch 是留洞，检索走的是 `embed_text`）。
   - `embed_batch`：逐批调用，`validate` 断言 `len(response.data) == len(batch)`
   - `embed_text`：`validate` 断言 `len(response.data) >= 1`
2. `ingestion.py`：`embed_batch` 调用套 `asyncio.to_thread`；`zip()` 前**再断言一次长度相等**（双保险）。
3. 检索路径的 `embed_text`（`ingestion.py:172` 经 `nodes.py:81`）：套 `asyncio.to_thread`。
4. **给 embedding SDK 单独设短超时**（connect 短、read 短，例如 30s），而不是新建专用线程池。理由：默认线程池 `min(32, cpu+4)` 够用，真正的风险是一个 300s 的慢请求长期占住线程，把别处的 `to_thread` 一起拖住；短超时 + deadline 是更便宜的杠杆。

### c4：`_verify_difficulty_by_glm` 接入统一边界

现在裸调 SDK（`:1322`）。改成走 `call_with_policy`（同一套超时/分类/退避/异常出口）。它的 `to_thread` 保持。

---

## 4. 明确不动

- 状态机、租约、心跳、收敛、slot、唯一约束（R2–R3）
- 优雅关停（R4）、重切脚本（R5）
- 出题质量参数（prompt / max_tokens / 难度阈值）
- 前端、不新增依赖

---

## 5. 验收

### 5.1 两类测试，别混

| 类别 | 用例 | 说明 |
|---|---|---|
| **改前可红**（回归测试，必须先跑红再改） | 连接池压力、embedding 429、套卡中途被删 | 能直接观测旧行为缺陷 |
| **改后契约**（防回归） | 出题不持连接、embedding 短返、deadline、检索不阻塞 | 改前没有入口可断言，属于契约锁定 |

### 5.2 用例清单

| 用例 | 断言 |
|---|---|
| 连接池压力（改前红） | 并发 **25**（> 池 20）个生成 + 1 个普通查询，普通查询 1s 内返回 |
| embedding 429（改前红） | stub 抛 429 两次后成功 → 最终成功；stub 抛 400 → **一次就失败**，不重试 |
| 套卡中途被删（改前红） | 生成中删卡 → `NotFoundException`（404），不是 500 |
| 出题不持连接 | stub LLM 挂起期间，另开会话能立刻拿到连接；生成期间 `checkedout` 峰值 1 且只在一瞬间 |
| embedding 短返 | stub 返回 `n-1` 条 → 任务失败、错误可读、**不写文件** |
| deadline | stub 每次耗时略小于剩余预算 → 抛 `DeadlineExceeded`，且**退避不越过 deadline**（补一条：剩余 100ms、退避要 3s 时直接抛，不睡） |
| 检索不阻塞 | 用 `loop.call_later` 调度一个定时任务，embedding stub 慢 2s，断言定时任务**准点触发**（不要用 `/api/health`，那条测不出事件循环阻塞） |

### 5.3 命令

```bash
cd backend
.venv/Scripts/python.exe -m pytest -q                 # 基线 290
.venv/Scripts/python.exe -m pytest -q -m integration  # 基线 126
```

---

## 6. 风险与回滚

| 风险 | 处置 |
|---|---|
| 移出事务后并发度上升，重复题概率上升 | c2 的"同事务查重 + 返回已有"兜住；硬约束在 R3 |
| `to_thread` 下并发线程上升 | 接受；用短超时而非专用线程池（见 c3.4） |
| 统一异常改变调用方错误处理 | 只新增 `UpstreamError`（503）与 `DeadlineExceeded`，业务异常（404/400）语义不变 |
| 调用包装吞栈 | 包装内 `raise ... from exc`，保留原栈 |

回滚：4 个提交独立，无 schema 变更。

---

## 7. 施工顺序

c1（边界模块）→ c3（embedding，面积小、先验 c1 好不好用）→ c2（出题移出事务，改动最重）→ c4（GLM 接入）→ c4 测试补全与"改前红"取证。

**每个提交都要跑两套测试**；c2 提交前必须贴出"改前连接池压力测试是红的"的证据（可以让测试先跑一次再改）。
