# final-speedrun

## 进度与待办先读 docs/ROADMAP.md

`docs/ROADMAP.md` 是本项目**唯一的待办台账**：当前路线 / 已完成 / 押后（含押后理由）/ 已知债务。

接手任何工作前先读它，不要凭记忆推断进度。**押后的事项不要当成遗漏重复决定一次**——那里写清了为什么押后。

完成工作或改变优先级后，同步更新该文件。

## 交差前必须跑验证（prove-it）

说「做完了」之前，下面三条至少跑过对应的那些，并在回复里贴命令与结果：

```bash
cd backend && .venv/Scripts/python.exe -m pytest -q                 # 默认套件
cd backend && .venv/Scripts/python.exe -m pytest -q -m integration  # 碰库的用例
cd frontend && pnpm test && pnpm exec vue-tsc --noEmit              # 单测 + 类型
```

**改了用户看得见的界面**，还要跑真浏览器用例并留下截图：

```bash
cd frontend && BASE_URL=http://localhost:5173 node e2e/quiz-history-verify.mjs
# 截图输出到 frontend/e2e/shots/quiz-history/
```

| 规则 | 由什么拦住 |
|---|---|
| 交差前跑通测试、贴结果 | `pytest` + `pnpm test`（命令见上） |
| 界面改动要在真浏览器里过一遍 | `frontend/e2e/quiz-history-verify.mjs` + 截图 |
| 前端依赖要用 pnpm 装 | 仓库只有 `pnpm-lock.yaml`；用 npm 装会写出 package-lock 并解析失败 |
| 跨模块只能调对方的 service，不许 import 对方的 repository | `tests/test_module_boundaries.py`（台账只许减，现为空） |
| 一张表的写只能来自拥有它的模块（只卡写、不卡读） | `tests/test_table_ownership.py`（同上） |

**踩过的坑（别再犯）**：

- `vue-router` 必须 `^4.5`（4.0.0 无 `exports` 字段，Vite 下整站白屏，报 `exports is not defined`）。
- Playwright 的 `page.route` 若用 glob `**/api/**`，会连 Vite 的 `/src/api/*.ts` 模块一起拦掉，页面白屏；用 `(url) => url.pathname.startsWith('/api/')` 这种谓词。
- 本机没有 Chrome，浏览器用例用 Playwright 自带 chromium（`chromium.launch()`，不要 `channel: 'chrome'`）。
- 服务单例在测试里必须换成测试 `session_factory`（见 `tests/notebook_test_utils.py` 的 `make_client`），否则连全局引擎那条连接绑在别的 event loop 上，报 `Event loop is closed`。
- **`.gitignore` 只保护路径，保护不了你粘进文档的副本**。2026-11-28 一次「验证报告」把 `Select-String backend\.env` 的输出贴进了 `docs/`，`.env` 明明被 ignore，key 却跟着公开仓库走了四天。现在有提交前扫描（`.githooks/pre-commit` → `backend/scripts/check_secrets.py`）拦这一类；克隆后先跑一次 `git config core.hooksPath .githooks`。

## 长任务契约（新代码必须满足）

新写的「多步 / 长耗时 / 后台跑」代码要逐条对得上下面 8 条。每条给的判据都是看一眼就能判真假的东西，不是原则。

1. **外部调用走统一出口**：模型与 embedding 调用只经客户端方法（`llm/chat.py`、`parsers/embedding.py`，内部都包 `llm/policy.py`）；`backend/tests/test_client_structure.py` 的 S1–S6 全绿，扫描豁免表只有 `llm/chat.py` / `config.py` / `parsers/embedding.py` 三行。
   *违反会怎样*：重试、预算、异常翻译各写一遍，某条路径静默少一种兜底；这条规则已经被违反过一次，而当时的模块注释正写着「都走这里」。
2. **每次外部调用有绝对预算**：调用点传 `deadline_at`（必填参数），算的是「到这一轮结束还剩多少」，不是每层各自 `timeout`。六个客户端方法少了它，S5 直接红。
   *违反会怎样*：上界变成「每层超时相乘」，实测能把一次出题拖成 90 分钟。
3. **产物写入与「完成标记」在同一个事务**：题目行与 `generated_count` / 终态写放在同一个 `session.commit()` 里。
   *违反会怎样*：崩在两次提交之间，库里题够数而卡片停在 `running`，前端永久转圈。
4. **状态 / 计数写入带持有条件**：`UPDATE … WHERE status='running' AND lease_token=:token` 这类守卫；`rowcount = 0` 就停手，不重试、不补写。
   *违反会怎样*：丢了租约的旧持有者仍能改状态，退出的人与接手的人各写一遍，计数翻倍。
5. **长任务有租约与心跳，且心跳不与外部调用串行**：心跳在独立循环里按固定间隔续，出题 / 解析的函数体内没有心跳调用。
   *违反会怎样*：单步卡 10 分钟等于心跳一起卡 10 分钟，活着的任务被判死行回收，同一张卡跑两遍。
6. **后台任务异常必须落日志**：每个 `asyncio.create_task(...)` 都挂 `add_done_callback`，或包一层 `try/except` 记 `logger.exception`。
   *违反会怎样*：Task 的异常既不打印也不传播，任务悄悄消失，日志里一个字都没有。
7. **关停时在途任务被取消并写终态**：`except asyncio.CancelledError` 单独写（它继承 `BaseException`，`except Exception` 抓不到），终态按产物行数落 `partial` / `failed`（`interrupted` 只属于「超租约回收到顶」那条来路）。那次写入必须包在 `asyncio.shield` 里：第二次取消会打断「读一次 + 写一次」，事务回滚后卡留在 `running`，而外层 `suppress` 把异常也吞了。等在途有上限（`SHUTDOWN_DRAIN_SECONDS`），到点只记 `quiz_worker_shutdown_forced`，不二次取消。
   *违反会怎样*：取消被漏掉，这批任务既不写终态也不回池，重启后只能干等租约过期。

   **例外（2026-11-28，Q5 异步判卷）**：一次性短任务（判一道题的模型调用，10s 预算）不写终态。取消后行停在 `judge_status='pending'`——那是「我们不知道结论」的合法中间态，且有恢复路径（滞留 `JUDGE_STALE_SECONDS` 后用户可重判）。前提是必须 `await` 到任务退出（`services/judge_scheduler.drain_judge_tasks`，`close_db()` 之前），否则会带着未提交事务活到 `close_db()` 之后。同一条豁免的另一半：判卷的互斥物是进程内在途集合，不是租约列（第 5 条同样不适用），多进程部署时要给 `user_quiz_history` 加 `judge_claim_at` 做 CAS。
8. **批量改已有数据要幂等**：版本号或唯一约束定幂等键，先 dry-run 数一遍影响行数，再落地。
   *违反会怎样*：重跑一次就多一批重复行，回滚还得手工删。

违反这些的实例见 `docs/audit-agent-fallbacks.md`。

## graphify（代码知识图谱）

查代码结构时先跑图谱，再 grep / 读源文件：

```bash
graphify query "<问题>" --budget 400   # 检索相关子图
graphify explain "符号名"               # 某符号的全部连接 + 行号
graphify path "A" "B"                  # 两符号间最短调用路径
graphify god-nodes --top 10            # 连接最多的符号（改动影响面）
```

代码改过之后、或结果明显过时时，先重建再查（纯 AST，不调 LLM，免费）：

```bash
graphify extract . --code-only && graphify cluster-only . --no-label
```

图数据在本地 `graphify-out/`（**不入库**，随代码变动会过时）：查之前先按上面的命令重建，
`GRAPH_REPORT.md` 只用于整体架构浏览，不要当成当前事实。
文档/图片的语义抽取需要 LLM 后端 Key（当前环境只有智谱 key，graphify 不支持），因此不要尝试建语义图。

## 长期记忆约定（OpenViking）

- **唯一「当前」记忆**：`viking://user/default/memories/entities/项目/final-speedrun.md`。可变状态只写这里，用 `write` 覆盖同一个 URI，不要用 `remember` 抽取生成新的状态文件。
- **历史事件只留指针**：第一行写 `状态：历史`，正文只写「已被 <当前 URI> 取代」，不写测试数字、不写下一步计划。
- **仓库是事实源**：`docs/STATUS.md` 与 `docs/ROADMAP.md` 优先于记忆；记忆与仓库冲突时以仓库为准，并当轮修正记忆。
- **路线变化的顺序**：先改 `docs/ROADMAP.md`（决策与候选），再更新当前记忆，最后把旧记忆降级或 `forget` 删除。
- **会话开始**：先读 `docs/STATUS.md` / `docs/ROADMAP.md`；记忆只用来补上下文，不当作进度证据。
