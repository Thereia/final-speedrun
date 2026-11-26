# 长耗时流程的中断与兜底审计

> **状态说明**：只读审计。对象是工作区当前 HEAD `1f71383`（2026-11-26，工作区干净）。本轮没有改任何生产代码、没有起服务、没有起端口、没有提交、没有对真库做写操作。
> 每一条结论都带 `文件:行号`；凡是从配置/超时算术推出来的数字标「**推算**」，凡是读了代码但没实际触发过的运行时行为标「**推断**」，凡是需要启动环境才能确认的标「**未验证**」。
> 审计问题：主循环（提示词 → 思考 → 调工具 → 再思考）之外的**每一个多步/长耗时环节，中途被打断时到底会发生什么**。

---

## 0. 判据

一个环节算「有兜底」，必须同时满足三条：

1. **有租约或超时** —— 进程死掉之后，状态不会永远停在中间态；
2. **有幂等** —— 重试不会多写一条；
3. **终态可判** —— 用户能看到「失败了/中断了」，并且有下一个动作可点。

按这三条打分，仓库现状是：**对话链路做得很干净（三分之二达标），出题链路是半成品（三条都缺一角），入库链路靠启动清扫兜住，Redis 那条线是"设计说 fail-open、实际 fail-closed"的错位**。

---

## 1. 一页结论

| 环节 | 最坏情况 | 判定 |
|---|---|---|
| 对话流式（SSE） | SIGKILL 时上一轮提问与回答一起消失；取消/失败都有终态行 | 能自愈（靠用户重发） |
| 出题管线 | 崩溃后 10 分钟内重启 → 卡片永久 `running`，前端永久转圈 | **会永久坏掉** |
| 出题管线 | 一题跑超租约 → 被判 `interrupted`，但题已经写进去，状态撒谎 | **会永久坏掉（状态错）** |
| 出题管线 | 一条 DB 连接挂在整段 LLM 重试上（推算最长 90 分钟） | **会拖垮全站** |
| 资料入库 | 进程被杀 → 磁盘孤儿文件；只在「下一次重启且已过 1 小时」清 | 能自愈但要等 |
| 资料入库 | 解析 + embedding 全程同步，阻塞事件循环 | **会拖垮全站** |
| 偏好复盘 | 游标不推进，下次打开笔记本重做；写库同事务 + CAS | 能自愈但要等（设计正确） |
| 工具循环 | 只有内存上限，中断即丢；无持久中间态 | 只影响体验（烧 token） |
| Redis | 挂掉时：限流放行、偏好缓存放行、**鉴权全站 500** | 必须修（可用性 + 语义错位） |
| 事务边界 | 出题「题目行」与「计数」两个事务；删号「库→盘→Redis」三步 | 必须修（不一致） |

---

## 2. 逐流程明细

### 2.1 对话流式生成（SSE）

| 环节 | 中断点 | 现在的行为 | 会不会卡死/不一致 | 有没有恢复 | 缺什么 |
|---|---|---|---|---|---|
| 整轮落库 | 客户端断开 | 生成器被 close，`async for` 之后的落库不执行；`finally` 检测到终态未认领 → 甩独立任务写「提问 + 半截正文 + interrupted 运行记录」([runner.py:311](backend/agent/runner.py#L311)、[runner.py:353](backend/agent/runner.py#L353)) | 不会；一条终态行，不重复 | 有（用户点重试） | 无 |
| 整轮落库 | 进程 SIGKILL / OOM | **什么都不写**：唯一写库点在 `async for` 之后 ([runner.py:270](backend/agent/runner.py#L270))，提问与回答在同一个事务里 ([chat_service.py:300](backend/services/chat_service.py#L300)) | 不会卡死（`generation_runs` 从不预写 `running`，见 [chat_service.py:372](backend/services/chat_service.py#L372)） | 用户只能重打一遍 | **提问丢失**：刷新后那一问不存在（这是 `write_turn` 放循环之后的已知代价，[chat_service.py:38](backend/services/chat_service.py#L38) 写明了取舍） |
| 整轮落库 | 优雅关闭（SIGTERM） | 在途 SSE 被取消 → 走「已中断」分支 → lifespan 退出前 `drain_background_writes` 等它落地 ([main.py:70](backend/main.py#L70)、[runner.py:98](backend/agent/runner.py#L98)) | 不会 | 有 | — **推断**：依赖 uvicorn 先投递取消再跑 lifespan shutdown，未跑起来验证 |
| 上游超时 | 首字 90s / 分片 90s / 整轮 240s ([config.py:62](backend/config.py#L62)、[runner.py:203](backend/agent/runner.py#L203)) | 抛 `TimeoutError` → 写 failed 行（≤200 字文案）+ failed run → error 帧 | 不会 | 有（前端显示「可重试」） | 超时被丢掉的同步流不会被真正关闭（**推断**） |
| 用户点停止 | `controller.abort()` ([notebooks.ts:484](frontend/src/stores/notebooks.ts#L484)) | 服务端按断开处理，写 interrupted；前端保留已收到的 token | 界面与库可能短暂不一致：`done` 帧在路上时用户点取消 → 界面说已取消、库是一条 ok 回答 | 刷新即一致 | `cancel()` 没有等待服务端终态 |
| 重新生成取消 | 同上 | 旧回答原样保留（`interrupt_args` 返回 None，[chat_service.py:769](backend/services/chat_service.py#L769)） | 不会 | 有 | 无 |
| 重新生成失败 | 上游报错 | 只写 failed run，不动 messages ([chat_service.py:789](backend/services/chat_service.py#L789)) | 不会 | 有 | 无 |
| **并发两轮** | 同一笔记本两个标签页 / 双击 | 无任何串行化：`write_turn` 的删除子句是 `ORDER BY created_at DESC LIMIT 1`，删的是「此刻最后一条 assistant」，不是「本轮要替换的那条」([chat_service.py:317](backend/services/chat_service.py#L317)) | **会不一致**：重新生成时两个请求互删对方刚写的回答；普通发送时两轮交错写入，回答与提问的顺序靠 1 微秒偏移勉强对齐 ([chat_service.py:298](backend/services/chat_service.py#L298)) | 无 | 每笔记本一把锁，或给本轮一个 `turn_id` 幂等键 |
| SSE 收尾 | 连接被中间层掐断 | 序号 + `last_seq` 让前端判「收不全」([api/chat.py:223](backend/api/chat.py#L223)、[notebooks.ts:594](frontend/src/stores/notebooks.ts#L594)) | 不会 | 提示重试 | 无（这一块是全仓做得最细的） |

### 2.2 出题异步管线（`quiz_generation_worker` + `quiz_sets`）

| 环节 | 中断点 | 现在的行为 | 会不会卡死/不一致 | 有没有恢复 | 缺什么 |
|---|---|---|---|---|---|
| 抢卡 | 重复排期 / 两个进程 | 条件 UPDATE `CLAIMABLE → running`，抢不到就返回 ([worker:150](backend/workers/quiz_generation_worker.py#L150)、[quiz_set_service.py:84](backend/services/quiz_set_service.py#L84)) | 不会 | — | 无（这块正确） |
| 进程被杀 | SIGKILL 后**立刻**重启 | 启动扫描只捞「心跳早于 now-600s」的 running ([worker:359](backend/workers/quiz_generation_worker.py#L359)、[worker:80](backend/workers/quiz_generation_worker.py#L80))；刚死的卡心跳是 1 分钟前 → **不捞**。而轮询器只捞 `pending` / 可重试 `failed` ([quiz_set_service.py:188](backend/services/quiz_set_service.py#L188))，永远不再看 running | **永久卡死**：卡片永远 `running`，前端 2 秒轮询永远不停 ([quizSets.ts:56](frontend/src/stores/quizSets.ts#L56))，`fill-failures` 又不接受 running ([quiz_set_service.py:402](backend/services/quiz_set_service.py#L402)) → 用户无任何出路 | **只有**下一次重启且距崩溃 > 10 分钟 | 租约回收要进轮询循环（每轮扫一次），不能只在启动扫一次 |
| 心跳粒度 | 一道题跑很久 | 心跳每题刷一次 ([worker:220](backend/workers/quiz_generation_worker.py#L220)、[worker:261](backend/workers/quiz_generation_worker.py#L261))；但单题的配置上限 = 外层 3 次 × `_ask_json` 2 次 × HTTP 3 次 × 读超时 300s = **5400s，是 600s 租约的 9 倍**（[quiz_generation_service.py:1177](backend/services/quiz_generation_service.py#L1177)、[quiz_generation_service.py:655](backend/services/quiz_generation_service.py#L655)、[llm/chat.py:101](backend/llm/chat.py#L101)、[llm/chat.py:40](backend/llm/chat.py#L40)）**推算** | **会**：另一个进程（多实例、或本地 `--reload` 起的新进程）的启动扫描会把**还在跑**的卡判成 `interrupted` | 部分：卡片可被 `fill-failures` 接着跑 | 心跳要与「正在调模型」解耦（后台定时刷），或租约 ≫ 单题上限 |
| 收尾 | 上面的误判之后 | `update_fields` 没有状态条件 ([quiz_set_service.py:120](backend/services/quiz_set_service.py#L120)) → 计数照样往上写；`finish()` 要求 `running`，状态已变 → 返回 False，而返回值被**丢掉** ([worker:273](backend/workers/quiz_generation_worker.py#L273)) | **会**：卡片显示「上次生成中断」，题却已经在里面；`completed_at` 永远空 | 用户点补全 | 计数写入应带 `WHERE status='running'`，收尾失败要落日志 |
| 单题落库 vs 计数 | 在「题写完」与「计数写」之间被杀 | 两道真话：题目行 commit 在 [quiz_generation_service.py:1397](backend/services/quiz_generation_service.py#L1397)，`generated_count` 在另一个事务里 [worker:261](backend/workers/quiz_generation_worker.py#L261) | **会**：重跑时 `missing = requested - 旧generated_count` 会多出一道题 → `requested=5` 的卡实际 6 道，`detail` 返回 6 条而卡片写 5 | 无 | 计数从 `COUNT(*) FROM quizzes` 推导，或让计数与题目行同事务 |
| 自动重试 | 跑到一半又失败 | 只对 `failed` 生效、最多 1 次、不退避 ([worker:132](backend/workers/quiz_generation_worker.py#L132)、[worker:83](backend/workers/quiz_generation_worker.py#L83)) | 不会 | 有（1 次） | 用户点一次「重试」也会把 `auto_retries_used` 计掉（[worker:158](backend/workers/quiz_generation_worker.py#L158)）→ 之后自动重试永久关闭 |
| 管线异常 | `_run_pipeline` 抛错 | 兜底 `_fail_quietly` 把 running 记成 failed ([worker:284](backend/workers/quiz_generation_worker.py#L284)) | 不会 | 有 | `CancelledError` 不是 `Exception` → 任务被取消时**兜底不跑**（同上，落回「永久 running」） |
| 关停 | 优雅关闭 | `main.py` 只取消轮询器任务 ([main.py:66](backend/main.py#L66))；`schedule_generation` 起的后台任务集 ([worker:436](backend/workers/quiz_generation_worker.py#L436)) **不取消也不等待**，事件循环关闭时被硬掐 → 正好停在「题已写、计数未写」的窗口 | 会（见上一行） | 无 | 关停时把 `_background_jobs` 也 drain 掉 |
| 排队 | 多张卡 | 轮询器串行，一张卡跑几分钟就占满整轮 ([worker:377](backend/workers/quiz_generation_worker.py#L377))；同时每张卡又各起一个任务，无并发上限 | 不会坏，只是排在后面的人等很久 | — | 并发上限 + 队列 |
| 连接占用 | 单题长跑 | `async with self._session()` 在**整个重试循环外面**打开 ([quiz_generation_service.py:1170](backend/services/quiz_generation_service.py#L1170))，循环里只有 LLM 调用，直到 [quiz_generation_service.py:1397](backend/services/quiz_generation_service.py#L1397) 才 commit → 一条连接被独占整段 LLM 时间 | **会拖垮全站**：池 20 + 溢出 10 ([database.py:17](backend/storage/database.py#L17)、[config.py:25](backend/config.py#L25))，30 张卡同时跑就耗尽；其余请求等 `pool_timeout` 后 500 | 无 | 把 LLM 调用挪到事务外，写完再开短事务 |

### 2.3 资料入库（上传 → 解析 → 切块 → embedding）

| 环节 | 中断点 | 现在的行为 | 会不会卡死/不一致 | 有没有恢复 | 缺什么 |
|---|---|---|---|---|---|
| 落盘 | 写盘后进程被杀 | 文件已在盘上，`files` 行没有 → 无入口可见、无入口可删 ([file_service.py:122](backend/services/file_service.py#L122)) | 不会卡死，只占磁盘 | 启动清扫：删「无 files 行且 mtime > 1 小时」的文件 ([file_service.py:388](backend/services/file_service.py#L388)、[file_service.py:429](backend/services/file_service.py#L429))，但**只在启动时跑一次** ([main.py:38](backend/main.py#L38)) → 崩溃后 1 小时内重启则这次不清，得等下一次重启 | 清扫进定时任务 |
| 解析 / embedding 失败 | 异常 | `except BaseException` 删盘上文件，不留孤儿 ([file_service.py:144](backend/services/file_service.py#L144)) | 不会 | 用户重传 | 无（这块正确） |
| 并发重复上传 | 两个请求同内容 | 唯一约束 (user_id, sha256, category) ([models.py:155](backend/storage/models.py#L155)) → 输的走 `IntegrityError` 分支，复用赢家 ([file_service.py:135](backend/services/file_service.py#L135)) | 不会 | 自动 | 无（幂等做对的一处） |
| 关系挂载 | `files` 写好、`notebook_files` 失败 | 两个独立事务 ([ingestion.py:110](backend/parsers/ingestion.py#L110) vs [file_service.py:152](backend/services/file_service.py#L152)) | 会：文件行存在但不出现在任何笔记本 | 重传同内容会命中去重并补挂关系（[file_service.py:107](backend/services/file_service.py#L107)） | 合成一个事务，或提供「修复」入口 |
| **事件循环** | 大文件 / 网关慢 | 解析同步 ([ingestion.py:86](backend/parsers/ingestion.py#L86))、`embed_batch` 同步且循环内串行 ([ingestion.py:107](backend/parsers/ingestion.py#L107)、[embedding.py:31](backend/parsers/embedding.py#L31))；每批读超时 300s ([config.py:9](backend/config.py#L9))、批量 25 ([embedding.py:14](backend/parsers/embedding.py#L14)) → 一份 58 块的课件 = 3 批（实测块数见 [STATUS.md:54](docs/STATUS.md#L54)） | **会拖垮全站**：整个事件循环冻结，SSE 出不了字、出题 worker 停摆、看门狗全哑 | 无 | `to_thread` / `run_in_executor`（工具调用与复盘都做了，见 [nodes.py:596](backend/agent/nodes.py#L596)、[scheduler.py:209](backend/preferences/scheduler.py#L209)） |
| 上传体积 | 超大文件 | `await file.read()` 整包进内存 ([api/files.py:49](backend/api/files.py#L49))，服务层只校验后缀/空/文件名长度 ([file_service.py:93](backend/services/file_service.py#L93)) | 会 OOM | 无 | 大小上限 + 流式落盘 |
| 上传超时 | 客户端等不及断开 | 服务端继续跑完（无 `asyncio.CancelledError` 传进来，因为同步段阻塞）；文件与 chunks 照常入库 | 会：用户以为失败，实际成功，重传走去重 | 去重兜住 | 无（副作用可接受） |

### 2.4 偏好学习复盘（每 6 条用户消息触发）

| 环节 | 中断点 | 现在的行为 | 会不会卡死/不一致 | 有没有恢复 | 缺什么 |
|---|---|---|---|---|---|
| 触发 | 对话失败 / 取消 | `on_turn_completed` 只在流正常结束后叫（[chat_service.py:830](backend/services/chat_service.py#L830)）；取消与失败都到不了 | 不会（游标不动） | 打开笔记本时补做一次 ([api/notebooks.py:114](backend/api/notebooks.py#L114)、[scheduler.py:155](backend/preferences/scheduler.py#L155)) | — |
| 触发 | 排任务时抛错 | 只记 warning ([chat_service.py:832](backend/services/chat_service.py#L832)) | 不会 | 同上 | — |
| 并发触发 | 同笔记本两处同时叫 | 进程内 per-notebook `asyncio.Lock`；跨进程靠 `WHERE version = :expected` 的 CAS ([scheduler.py:170](backend/preferences/scheduler.py#L170)、[store.py:170](backend/preferences/store.py#L170)) | 不会（后写者输，整份不落） | 下一轮重做同一段窗口 | 输的那一方白烧一次模型调用（无重放保护，可接受） |
| 写库 | 提交瞬间被杀 | 文档 + 游标**同一个事务** ([store.py:148](backend/preferences/store.py#L148)、[store.py:189](backend/preferences/store.py#L189))；`IntegrityError` 也整份放弃 ([store.py:210](backend/preferences/store.py#L210)) | 不会 | 下次重做 | 无（这块是范本） |
| 复盘调用 | 上游超时 / 非法 JSON | 一律返回 None，不写库 ([reviewer.py:96](backend/preferences/reviewer.py#L96)、[reviewer.py:104](backend/preferences/reviewer.py#L104))；还有「旧内容非空却回空」的保护 ([reviewer.py:127](backend/preferences/reviewer.py#L127)) | 不会 | 下次重做 | 后台任务没进 shutdown drain（[main.py:71](backend/main.py#L71) 只 drain 执行器的），关停即丢，靠下次补 |
| 成本 | 每次都喂整份 Markdown | 冲突时那次调用作废 | 不会 | — | 无 |

### 2.5 工具调用循环（`agent/nodes.py`）

| 环节 | 中断点 | 现在的行为 | 会不会卡死/不一致 | 有没有恢复 | 缺什么 |
|---|---|---|---|---|---|
| 轮数 / 补搜上限 | 模型反复要工具 | `MAX_TOOL_ROUNDS=3`、`MAX_CALLS_PER_ROUND=2`、`MAX_EXTRA_SEARCHES=2`，到顶写 `force_final` ([nodes.py:224](backend/agent/nodes.py#L224)、[nodes.py:231](backend/agent/nodes.py#L231)、[nodes.py:712](backend/agent/nodes.py#L712)) → 下一轮 `tools=[]`，条件边回 END | 不会死循环 | — | 上限是内存态，客户端重试即重置（烧的是真额度） |
| 工具执行 | 工具跑到一半断开 | 无中间态落库（`tool_messages` 只在 state 里）；取消时只写半截正文 + `sources` | 不会 | — | 已花掉的工具调用的 token 没法算/没法退 |
| 单个工具 | 工具挂住 | 加工工具有 60s 上限 ([nodes.py:227](backend/agent/nodes.py#L227)) + 异常降级成 tool 消息 ([nodes.py:599](backend/agent/nodes.py#L599)) | 不会 | 模型换说法 | `search_evidence` 与 `read_document` **没有单独超时**，靠整轮 240s 兜 |

### 2.6 Redis：fail-open 还是 fail-closed

| 用途 | 挂掉时的行为 | 判定 | 证据 |
|---|---|---|---|
| 限流 | **放行**（fail-open，有注释声明） | 设计如此 | [rate_limit.py:143](backend/middleware/rate_limit.py#L143) |
| 偏好缓存 | **放行**，照旧读库 | 设计如此 | [store.py:69](backend/preferences/store.py#L69)、[store.py:95](backend/preferences/store.py#L95) |
| **token 黑名单 / 账号失效** | **不兜底**：`redis.exists/get` 抛错直接冒到全局处理器 → 每个需要登录的请求 **500** | **实际是 fail-closed，但表现成整站不可用**（不是安全洞，是可用性事故） | [dependencies.py:78](backend/auth/dependencies.py#L78)、[auth.py:269](backend/api/auth.py#L269) |
| 登录失败计数 | 同上，`redis.get` 无兜底 → 登录 500（撞库保护没被绕过，但登录全挂） | 同上 | [auth.py:190](backend/api/auth.py#L190) |
| 登出吊销 | 同上，`_blacklist_token` 无兜底 → 500 且**没吊销** | 危险：客户端若吞掉 500 会以为已登出 | [auth.py:233](backend/api/auth.py#L233)、[auth.py:120](backend/api/auth.py#L120) |
| 对话状态 | **不用 Redis**（全部在 PG） | 好消息 | [cache/keys.py:1](backend/cache/keys.py#L1) 列全了所有 key |
| 探针 | `/api/health` 免限流且不做 Redis ping；`init_redis` 是懒连接 ([redis_client.py:13](backend/storage/redis_client.py#L13)) | **Redis 全挂时探针仍 200** → 平台判定健康、不重启、业务全 500 | [rate_limit.py:46](backend/middleware/rate_limit.py#L46)、[main.py:36](backend/main.py#L36) |
| 吊销数据的持久性 | compose 里 redis 没有任何 `command:`，即默认 RDB、无 AOF ([docker-compose.yml:23](docker-compose.yml#L23)) → 重启/崩溃可能回退到上一份快照，`blacklist:*` / `pwd_changed:*` / `deleted_user:*` 一起回退 → **已登出/已删号的旧 token 复活**（access 剩余 ≤15 分钟，refresh ≤7 天） | 需要 AOF 或把这些标记落库 | 同上；**未验证**运行时容器实际配置 |

一句话：**安全相关的两条（吊销、撞库）事实上都是 fail-closed 的，但没有人显式写这个决定**，所以 Redis 抖动时的用户看到的是「全站 500」，而文档/注释里写的是「限流 fail-open，不会放大成 5xx」（[rate_limit.py:10](backend/middleware/rate_limit.py#L10)）——两个口径在同一个请求里同时成立：限流放行了，鉴权 500 了。

### 2.7 数据库事务边界：哪里「写一半」

| 写操作 | 边界 | 现在 | 会不一致吗 |
|---|---|---|---|
| 一轮对话 | 提问 + 回答 + `last_message_at` | **同一事务** ([chat_service.py:300](backend/services/chat_service.py#L300)) | 不会（做对） |
| 对话 vs 运行记录 | messages ↔ generation_runs | 两个事务，写 run 失败只记日志 ([runner.py:475](backend/agent/runner.py#L475)) | 会：`message_id` 恒为 NULL（[chat_service.py:381](backend/services/chat_service.py#L381) 自认），且有回答无 run |
| 出题 | 题目行 ↔ `generated_count` ↔ `status` | 三个事务（[quiz_generation_service.py:1397](backend/services/quiz_generation_service.py#L1397)、[worker:261](backend/workers/quiz_generation_worker.py#L261)、[worker:273](backend/workers/quiz_generation_worker.py#L273)） | **会**：计数、状态、真实题目行三者可以互相矛盾 |
| 文件入库 | files + chunks ↔ notebook_files | 两个事务 | 会（可用去重自愈） |
| 删号 | DB 删 → 磁盘删 → Redis 标记 | 三步非原子 ([auth.py:334](backend/api/auth.py#L334)、[auth.py:340](backend/api/auth.py#L340)、[auth.py:348](backend/api/auth.py#L348)) | **会**：中间被杀 → 盘上残留（清扫能收）+ **旧 token 未废**（`get_current_user` 只读 JWT 与 Redis，永不打库，[dependencies.py:92](backend/auth/dependencies.py#L92)）→ 剩余有效期内旧 access token 照常能用 |
| 做题提交 | `MAX(attempt_number)+1` 再插入 | 读-加-写无锁 ([quiz_submission_service.py:103](backend/services/quiz_submission_service.py#L103))，唯一索引兜底 ([models.py:606](backend/storage/models.py#L606)) | 会：连点两次提交 → 一次 IntegrityError → 500（丢一次作答，不是重复写） |
| 偏好 | 文档 + 游标 | 同一事务 + CAS | 不会（做对） |

---

## 3. 三类处置

### 3.1 会永久坏掉的（必须修）

按严重度排序：

1. **`running` 只靠启动扫描回收** → 崩溃后 10 分钟内重启，卡片永久 `running`、前端永久转圈、无任何重试入口。[worker:359](backend/workers/quiz_generation_worker.py#L359)、[worker:390](backend/workers/quiz_generation_worker.py#L390)、[quiz_set_service.py:188](backend/services/quiz_set_service.py#L188)、[quiz_set_service.py:402](backend/services/quiz_set_service.py#L402)
2. **一条 DB 连接被挂在整段 LLM 重试循环上**（推算单题最长 5400s），无并发上限 → 30 张卡就能耗尽连接池，全站 500。[quiz_generation_service.py:1170](backend/services/quiz_generation_service.py#L1170)、[database.py:17](backend/storage/database.py#L17)
3. **心跳粒度与租约量级错配**（1 题一次心跳 vs 单题上限 90 分钟）→ 活着的卡被判 `interrupted`；随后计数仍写入、`finish()` 静默失败 → 状态撒谎。[worker:220](backend/workers/quiz_generation_worker.py#L220)、[quiz_set_service.py:120](backend/services/quiz_set_service.py#L120)、[worker:273](backend/workers/quiz_generation_worker.py#L273)
4. **每轮对话检索里的同步 embedding** → 一次网关抖动冻结整个事件循环，连取消都投递不进来。[ingestion.py:172](backend/parsers/ingestion.py#L172)、[nodes.py:81](backend/agent/nodes.py#L81)、[config.py:9](backend/config.py#L9)
5. **题目行与计数分两个事务** → 崩溃窗口内重试会多出一道题；`requested=5` 的卡出现 6 道题。[quiz_generation_service.py:1397](backend/services/quiz_generation_service.py#L1397)、[worker:261](backend/workers/quiz_generation_worker.py#L261)
6. **Redis 不可用时鉴权无兜底**，而探针仍 200（限流 fail-open + 懒连接）→ 平台以为健康，用户全站 500。[dependencies.py:78](backend/auth/dependencies.py#L78)、[rate_limit.py:143](backend/middleware/rate_limit.py#L143)、[rate_limit.py:46](backend/middleware/rate_limit.py#L46)
7. **删号三步非原子**，中间被杀 → 旧 access token 在剩余有效期内继续可用（≤15 分钟）。[auth.py:334](backend/api/auth.py#L334)
8. **同一笔记本的并发轮次无串行化**，重新生成的删除子句删的是「此刻最后一条」→ 两个标签页互删回答。[chat_service.py:317](backend/services/chat_service.py#L317)
9. **上传无体积上限**，整包进内存 + 同步解析 → 单请求可 OOM。[api/files.py:49](backend/api/files.py#L49)、[file_service.py:93](backend/services/file_service.py#L93)
10. **出题后台任务不随关停 drain**，优雅重启正好把它掐在「题已写、计数未写」的窗口。[worker:436](backend/workers/quiz_generation_worker.py#L436)、[main.py:66](backend/main.py#L66)

### 3.2 能自愈但要等（可接受，写清自愈条件）

| 现象 | 自愈条件 | 证据 |
|---|---|---|
| 磁盘孤儿文件 | 下一次**进程启动**，且该文件 mtime 已超 **1 小时**（两个条件都得满足；启动早于 1 小时则本次跳过，要再等一次重启） | [file_service.py:388](backend/services/file_service.py#L388)、[file_service.py:429](backend/services/file_service.py#L429)、[main.py:38](backend/main.py#L38) |
| 出题卡停在 `running` | 下一次进程启动，且距最后心跳 **> 10 分钟**（"10 分钟租约"） | [worker:80](backend/workers/quiz_generation_worker.py#L80) |
| 出题 `failed` | 轮询器下一轮自动重试（**1 次**，不退避）：`failed` + `auto_retries_used < 1` | [worker:132](backend/workers/quiz_generation_worker.py#L132)、[quiz_set_service.py:200](backend/services/quiz_set_service.py#L200) |
| 出题 `partial` | 用户点「补全」；系统**不会**自动补 | [worker:16](backend/workers/quiz_generation_worker.py#L16)、[api/quiz_sets.py:257](backend/api/quiz_sets.py#L257) |
| 偏好复盘未跑 | 下一次「回答落库」或「打开笔记本」触发，窗口从头重算（游标不动） | [scheduler.py:195](backend/preferences/scheduler.py#L195)、[api/notebooks.py:114](backend/api/notebooks.py#L114) |
| 偏好 CAS 冲突 | 下一轮复盘重做同一段窗口（白烧一次模型调用） | [store.py:184](backend/preferences/store.py#L184) |
| 单题失败 | 题不写库，`failed_count+1`，继续下一题，最终落 `partial` | [worker:235](backend/workers/quiz_generation_worker.py#L235) |
| 知识点提炼失败 | 降级为按片段出题，`knowledge_point_id` 为 NULL，卡照常收尾 | [worker:30](backend/workers/quiz_generation_worker.py#L30)、[quiz_generation_service.py:947](backend/services/quiz_generation_service.py#L947) |
| 文件行存在但没挂关系 | 用户重传同一份内容 → 去重命中 → 补挂关系 | [file_service.py:109](backend/services/file_service.py#L109) |
| 生成失败 / 取消的那一轮 | 库里留 failed / interrupted 行，下一步动作是「重试 / 重新生成」 | [runner.py:353](backend/agent/runner.py#L353)、[chat_service.py:789](backend/services/chat_service.py#L789) |

### 3.3 只影响体验的（可缓）

1. 重启丢掉在途一轮：提问与回答一起消失，用户重打一遍（[runner.py:270](backend/agent/runner.py#L270)）。这是「整轮一个事务」的代价，取舍已写在 [chat_service.py:38](backend/services/chat_service.py#L38)。
2. 用户点取消时，`done` 帧竞态会让界面显示「已取消」而库里是完整回答，刷新即一致（[notebooks.ts:604](frontend/src/stores/notebooks.ts#L604)）。
3. 已花掉的 token 无计量、无额度补偿：`generation_runs` 只记时延与帧数，没有 token 数（[chat_service.py:357](backend/services/chat_service.py#L357)）。
4. 超时被丢弃的生成器线程不会被真正终止，上游请求可能把剩下的 token 收完（**推断**，[nodes.py:396](backend/agent/nodes.py#L396)、[llm/chat.py:182](backend/llm/chat.py#L182)）。
5. 出题串行排队：一张卡跑几分钟，后面的卡等（[worker:377](backend/workers/quiz_generation_worker.py#L377)）。
6. 做题连点提交 → 一次 500（[quiz_submission_service.py:103](backend/services/quiz_submission_service.py#L103)）。
7. 用户点一次「重试」就把自动重试额度计掉（[worker:158](backend/workers/quiz_generation_worker.py#L158)）。
8. 限流 key 的 `INCR` 与 `EXPIRE` 不是原子（[rate_limit.py:140](backend/middleware/rate_limit.py#L140)）：中间断掉会留一个无 TTL 的 key（只漏一点内存，窗口号在 key 里，不会误封下一分钟）。
9. `read_document` / `search_evidence` 没有单工具超时，靠整轮 240s 兜（[nodes.py:224](backend/agent/nodes.py#L224)）。

---

## 4. 四个必答问题

### 4.1 服务端重启后，正在跑的对话 / 出题 / 入库分别会怎样？用户看到什么？

| 在跑的东西 | 优雅关闭（SIGTERM） | 硬杀（SIGKILL / OOM / 断电） | 用户看到什么 |
|---|---|---|---|
| 对话 | 在途 SSE 被取消 → 「已中断」行落库（半截正文保留），由 lifespan 的 drain 等它写完（**推断**：[main.py:70](backend/main.py#L70)、[runner.py:311](backend/agent/runner.py#L311)） | **什么都没有**：提问与回答在同一个事务里，事务没开始写就死了（[chat_service.py:300](backend/services/chat_service.py#L300)） | 当前页面停在半截正文；**刷新后那一问消失**，只剩上一轮 |
| 出题 | 轮询器被 cancel；`schedule_generation` 起的后台任务被硬掐 → 卡停在 `running`（[main.py:66](backend/main.py#L66)、[worker:436](backend/workers/quiz_generation_worker.py#L436)） | 同上，且更早 | 卡片一直「生成中」，2 秒轮询不停；**重启后 10 分钟内不会再被扫到**，只能等下一次重启 |
| 入库 | 请求被 cancel → 落盘文件删掉（[file_service.py:144](backend/services/file_service.py#L144)） | 落盘文件留在磁盘，无 `files` 行 | 上传报错；重传会重新落一份（去重不命中），旧的那份成为孤儿，等下一次重启且超 1 小时才清 |

补充：`init_db` 用 advisory lock 串行化建表，多进程同时启动不会互炸（[database.py:77](backend/storage/database.py#L77)）；启动时会先扫出题残留、再扫孤儿文件（[main.py:36](backend/main.py#L36)）。

### 4.2 有没有哪个长任务没有租约或超时，一旦进程死掉就永远停在中间态？

有，而且是本次审计最硬的结论：**出题卡片的 `running` 是一个"只在重启那一刻才可能被回收"的中间态**。

- 回收扫描只在 `worker.start()` 里跑一次（[worker:390](backend/workers/quiz_generation_worker.py#L390)、[main.py:47](backend/main.py#L47)）；
- 扫描的门槛是「心跳早于 now-600s」（[worker:359](backend/workers/quiz_generation_worker.py#L359)），而刚死的进程心跳最多 600s 前 —— **重启得够快反而不满足条件**；
- 轮询器只看 `pending` / 可重试的 `failed`（[quiz_set_service.py:188](backend/services/quiz_set_service.py#L188)），永远不看 `running`；
- 用户的「补全」不接受 `running`（[quiz_set_service.py:402](backend/services/quiz_set_service.py#L402)）。

结论：**崩溃 + 10 分钟内重启 = 永久停在中间态**（唯一出路是再重启一次且间隔 > 10 分钟）。反例（做对的）：出题**从不预写 running 的运行记录**、对话运行记录从不写 `running`（[chat_service.py:372](backend/services/chat_service.py#L372)）——那两处压根没有中间态可卡。

另外两个「名义上有超时、实际上等于没有」的：单题上限 5400s ≫ 租约 600s（见 2.2）；上传入库没有任何整体超时（只有每批 300s，且阻塞事件循环，见 2.3）。

### 4.3 用户取消 / 断网后，已经花掉的 token 与已写入的半成品数据怎么处理？

- **token**：没有任何计量与补偿。`generation_runs` 只记 `first_token_ms / total_ms / frame_count / step_count`，没有 token 数（[chat_service.py:357](backend/services/chat_service.py#L357)）；出题侧每次调用只记 `max_tokens` 与 `finish_reason`（[quiz_generation_service.py:663](backend/services/quiz_generation_service.py#L663)）。取消后已发出的上游请求不会被真正终止（**推断**：`to_thread` 里的同步生成器无法被取消，[nodes.py:396](backend/agent/nodes.py#L396)），钱照付。
- **对话半成品**：取消 → 一条 `status=interrupted` 的 assistant 行，正文就是用户已看到的半截 + `sources`/`stages`（[chat_service.py:769](backend/services/chat_service.py#L769)）；它**不会**被喂回模型（[chat_service.py:477](backend/services/chat_service.py#L477)）。重新生成取消 → 旧回答原样保留，连 interrupted 行都不写（[chat_service.py:775](backend/services/chat_service.py#L775)）。
- **失败半成品**：正文被换成 ≤200 字失败说明，半截回答不写库（[chat_service.py:789](backend/services/chat_service.py#L789)、[failures.py:115](backend/agent/failures.py#L115)）。
- **入库半成品**：同一请求内失败 → 盘上文件删掉；进程被杀 → 盘上留文件、库里无行，等启动清扫（1 小时后）。
- **出题半成品**：**没有用户可用的取消入口**（[api/quiz_sets.py](backend/api/quiz_sets.py) 只有 7 个端点，无 cancel）；已生成的题逐题 commit 保留，卡最后落 `partial` 让用户决定补不补。
- **断网重试**：客户端重发 = 全新一轮，没有 `turn_id` 幂等键（[chat_service.py:105](backend/services/chat_service.py#L105) 的请求体里没有），所以「其实成功了但响应丢了」会变成库里两条提问两条回答，两轮都扣额度。

### 4.4 有没有「重试会重复写入」的地方（幂等性缺口）？

| # | 位置 | 缺口 | 后果 |
|---|---|---|---|
| 1 | 出题：[quiz_generation_service.py:1397](backend/services/quiz_generation_service.py#L1397) 题已 commit ↔ [worker:261](backend/workers/quiz_generation_worker.py#L261) 计数后写 | 计数不是从行推导的，崩溃后重跑按旧计数补缺额 | **多出一道题**（`requested=5` 得 6 道），且卡显示 5 |
| 2 | 对话：[chat_service.py:300](backend/services/chat_service.py#L300) | 没有 `turn_id` / 幂等键，`write_turn` 每次都插入 | 客户端超时重试 → 重复提问 + 重复回答 |
| 3 | 重新生成：[chat_service.py:317](backend/services/chat_service.py#L317) | 删除用「末尾一条」定位，不是「本轮要替换的那条」 | 并发时互删；重试会重复删/写 |
| 4 | 做题提交：[quiz_submission_service.py:103](backend/services/quiz_submission_service.py#L103) | `MAX(attempt_number)+1` 读-加-写无锁 | 并发撞唯一索引 → 500，丢一次作答 |
| 5 | 删号：[auth.py:334](backend/api/auth.py#L334) | DB/盘/Redis 三步无补偿，第二次调用会先在密码校验处 401 | 半途失败后**没有任何重试入口**，只能等孤儿清扫 + 标记 TTL |
| 6 | 上传：[file_service.py:135](backend/services/file_service.py#L135)、[models.py:155](backend/storage/models.py#L155) | 有唯一约束 + 去重命中 | **幂等（做对）** |
| 7 | 偏好：[store.py:170](backend/preferences/store.py#L170) | CAS + 同事务 | **幂等（做对）** |
| 8 | 出题抢卡：[worker:150](backend/workers/quiz_generation_worker.py#L150) | 条件 UPDATE | **幂等（做对）** |

---

## 5. 最容易被忽略、后果最重的一处

**一次出题把一条数据库连接攥在整段 LLM 重试循环上。**

```python
async with self._session() as session:          # quiz_generation_service.py:1170
    if await session.get(QuizSet, quiz_set_id) is None:   # 这里取到连接、开事务
        raise NotFoundException(...)
    for attempt in range(max_retries):          # 3 次
        generated = await self._generate_quiz_by_llm(...)   # 内部 2 次 × 3 次 HTTP
        verified  = await self._verify_difficulty_by_glm(...)
        quiz = await self._save_quiz(..., session=session)   # 直到这里才 commit（:1397）
```

- 代码读起来像一个普通事务，日志、指标、异常都不会提它；
- 单题在这段里最长可以待 **3 × 2 × 3 × 300s = 5400s ≈ 90 分钟**（超时乘法见 [quiz_generation_service.py:1177](backend/services/quiz_generation_service.py#L1177)、[quiz_generation_service.py:655](backend/services/quiz_generation_service.py#L655)、[llm/chat.py:101](backend/llm/chat.py#L101)、[llm/chat.py:40](backend/llm/chat.py#L40)）；**推算**，未实测；
- 池只有 20 + 溢出 10（[database.py:17](backend/storage/database.py#L17)、[config.py:25](backend/config.py#L25)），而出题任务**没有并发上限**（[worker:439](backend/workers/quiz_generation_worker.py#L439) 每次排期就 `create_task`）；
- 触发条件低得离谱：一个用户点「出 50 道题」就会连续占住连接 50 次，几个人同时点就满了。满了之后**所有**请求（包括正在流式输出的对话）在 `pool_timeout` 之后 500，日志里只有 `QueuePool limit ... overflow 10 reached`，看起来像数据库故障而不是出题队列问题；
- 顺带的副作用：90 分钟的 idle-in-transaction 会拖住 vacuum，长事务快照还会让表膨胀。

同一类错误的第二处（同一个根因：**长耗时段与资源持有段没有分开**）：检索路径上的同步 embedding（[ingestion.py:172](backend/parsers/ingestion.py#L172)），它连"连接"都不释放，直接把整个事件循环按在地上。仓库里工具调用、偏好复盘、流式取帧都老老实实包了 `asyncio.to_thread`（[nodes.py:596](backend/agent/nodes.py#L596)、[scheduler.py:209](backend/preferences/scheduler.py#L209)、[nodes.py:396](backend/agent/nodes.py#L396)），**唯独两个 embedding 调用没有**——这不是设计取舍，是漏。

---

## 6. 未验证清单

| 项 | 为什么没验证 | 怎么验 |
|---|---|---|
| uvicorn 优雅关闭时，在途 SSE 是否会先收到取消再跑 lifespan shutdown | 需要起服务 + 发 SIGTERM，本轮禁止起端口 | 起服务后 `kill -TERM`，看是否出现 `status=interrupted` 行 |
| 取消/超时后上游 HTTP 请求是否真的停止计费 | 需要真网关 + 账单侧观察 | 抓包或网关用量看取消后的 completion_tokens |
| Redis 容器实际是否开了 AOF | 只读了 compose 文件，没连运行中的容器 | `docker exec final-speedrun_redis redis-cli config get appendonly` |
| 单题真链路最长耗时是否真的逼近 5400s | 90 分钟量级，本次未跑 | 故意把 `CHAT_*` 超时调小，或在网关侧注入延迟 |
| 并发重新生成真的会互删 | 需要两个并发 SSE + 真库 | 两个标签页同时点重新生成，比 `messages` 行 |
| `_save_quiz` 与计数之间的崩溃窗口会多出一道题 | 需要杀进程注入 | 在题已 commit、[worker:261](backend/workers/quiz_generation_worker.py#L261) 的计数还没写之间 `os._exit(1)`，再重启跑一次，看 `requested` 与 `COUNT(*)` 是否对得上 |
