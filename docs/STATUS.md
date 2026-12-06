# 当前状态（唯一事实源）

> 最后更新：2026-11-28（同一天四单：① 问答范围落库——迁移 031 给 `messages` 加 `file_ids`、删 `user_quiz_history.judge_confidence`（均已在共享库执行）+ 刷新后「重新生成」沿用库里那份范围；② 填空题接入判卷——`needs_judge = quiz_type != single_choice`，判卷 prompt 覆盖两题型并写入数值规则；③ 判完才给什么（Q5b）——迁移 032 把三档落成 `user_quiz_history.judge_verdict`，四个出口按 verdict 分叉（判对 / partial 不给参考答案），「数值核对」行只在判错时拼，选择题改比 `option_index`，生成侧判据从「互子串」收紧到「normalize 全等」；④ 判卷异步化（Q5c）——提交落 `pending` 即返回、后台任务判完写库，详情两个投影（卡片任意状态 / 统计只认已判），`judging` 与 `unjudged` 拆开，关停 drain 排在 `close_db()` 之前，前端三态面板 + 轮询。基线 541 / 394 / 前端 445）。
> 2026-12-06 补：**后端目录按模块纵切** —— `modules/<域>/{api,service,repository}.py`，替代原来 api/services/storage 三层横切。测试基线不变（593 / 395 / 445）。
> 2026-12-04 补②：**本地模式历史 500** —— `messages.sources` 走原始 SQL 读回是 JSON 字符串，`_heal_sources` 当列表遍历，聊过一轮带 sources 的问答后再打开笔记本就 500。修法：读历史时统一 `json.loads`（`sources` / `stages` / `selected_tools` 一并），坏 JSON 原样返回不让整段历史挂掉。
> 2026-12-04 补：**混合检索**（问答预检索与补搜那条链路）——向量腿 + 关键词腿（内存 BM25，中文按字符二元组）
> 用 RRF 融合，`query_text` 为 None 时行为与改造前逐字一致。评测集 438 个知识点上 Hit@5 43.4% → **65.1%**
> （配对检验 109 条不一致、102 条变好，p<0.0001）。基线 593 / **395** / 前端 445；PG 路径另加一条契约用例，已在虚拟机那台真实库上跑过。
> 本文只写「现在是什么样」；历史过程见 git 提交。

## 一句话

上传课件/试卷，**只根据材料**回答问题的学习助手；单仓 FastAPI + LangGraph + PostgreSQL/pgvector + Vue 3。

## 已经能用

| 能力 | 现在的行为 |
|---|---|
| 界面 | 单页三栏：左栏笔记本列表 + 产物占位；右栏资料按课件/试卷分组（两组都可勾选启停、不显示切片数）、点角标开原文；左右栏可拖拽调宽并记忆；冷白/墨夜/纸墨单击循环切换；顶栏不再有笔记本下拉；没有独立引导页 |
| 后端分层 | 三个端口：`VectorStore`（pgvector SQL）、`NotebookRepository`（笔记本 SQL）、`Cache`（偏好缓存，get/set/delete）；service 不再直接写检索/笔记本 SQL |
| SQL 全部在 `storage/` | 业务层（`services/` `workers/` `parsers/` `preferences/`）**零 SQL 字符串**，由 `tests/test_storage_sql_structure.py` 扫 AST 守着；9 个仓库（`quiz_set` / `quiz_attempt` / `knowledge_point` / `exam` / `file` / `message` / `preference` / `user` / `notebook`）方法首参 `session`、调用方管事务 |
| SQL 双方言 | 同一份 SQL 文本两种库都能跑：模型三类型可移植（`Uuid` / `JSON` variant / `EmbeddingVector`），引擎按 `DATABASE_URL` scheme 分叉（SQLite 带 PRAGMA），PG 专有构造收进 `storage/dialect.py`，UUID/时间参数在连接级规范化（`storage/sqlite_bind.py`）。`DISTINCT ON`、`GROUPING SETS`、`LATERAL`、`generate_series`、`jsonb @>`、`regexp_replace`、`GREATEST`、`DELETE … USING` 已改写。SQLite canary 4 条（建表 / 空位 / 认领续租回收 / 撞槽）。**尚未完成**：向量语义检索的 Python 余弦实现（`<=>` 仍是 PG 专有），Redis 与用户系统未去 |
| 数据模型 | **一个笔记本 = 一段对话**：没有 conversations 表；messages / generation_runs 直接挂 notebook_id（CASCADE）；左栏只有会话（=笔记本） |
| 资料入库 | 课件：PDF/DOCX → 切块（400/120/0 + 句末对齐）→ embedding-3 → pgvector；试卷/作业：PDF 按页、DOCX 整份，**不向量化** |
| PDF 结构 | 三档来源：结构树（`tree`）→ 书签（`toc`）→ 无（`none`），闸门沿用 S1（标题 <3 条 / 单条 >80 字 / 同名 ≥60% / 覆盖率 <50%）+ PDF 侧「标题去空白后 ≥2 字」。**节只给块贴标签**：边界是页，块仍逐页切、不跨节、不跨页，30 份真实语料 **1845 块逐块零差异**（块数 / content / page_number 全等）。`files.structure_source` 实测 tree 18 条 / toc 1 条 / none 11 条；PDF 的 `chunker_version` 写 3（DOCX/MD/TXT 仍是 2），老 PDF 不回填，读侧 `section_idx IS NULL` 退回按页 |
| 检索 | 只查当前笔记本、已勾选、有向量的片段；预检索 5 段，带编号 `[n]` 与页码 |
| 检索范围（`file_ids`） | 问答可只在这些资料里检索：`ChatRequest.file_ids` → `AgentState.file_ids` → **预检索、补搜、试卷名单**三处同一个范围（模型多搜一次也越不过去）。省略 / null / 空数组三者在服务层统一折成 `None`（= 全部已启用资料），与出题那边同一份契约。非空时每个 id 必须属于本笔记本、属于当前用户、且已启用，否则**开流前 404**（不回显是哪个 id，也不分 403/404）；全选与一份都不勾都不传 `file_ids`，所以「空选 = 全部」只有一种写法。前端把输入框旁那行静态「范围：…」换成了可点开的选择器（只列课件，试卷不参与向量检索），全选 / 全不选 / 部分选都能提交 |
| 检索范围落库（迁移 031） | 范围跟着**那条提问**进库：`messages.file_ids`（jsonb，可空，`NULL` = 全部资料，**老行不回填**）。写侧在 `write_turn` 落提问行时写；重新生成不新增提问，但把库里那条提问的范围改成这一轮的（用户改了勾选再重跑，刷新后不会退回旧值）。读侧 `GET …/messages` 原样带回，前端 `Message.fileIds` 就从它来——**刷新之后「重新生成」用的是库里那份范围**，不再退回「全部」。越权闸门没挪位置：历史回来的 `file_ids` 同样在 `prepare` 开流前逐个校验，文件被移出笔记本后重跑仍是 404。`[]` 在库里不出现：读侧遇到也折成「全部」，与 `NULL` 同义 |
| 链路 | 检索结果带编号直接进生成；工具在生成中按需调用（每轮最多 2 次补搜）；首字 2.9–7.7s，Phase 0 6/6 |
| 回答 | 只读编号原文；资料不足说「资料里没有找到相关内容」；问候直接简短回应 |
| 补搜 | 模型可在生成中调 `search_evidence`，每轮最多 2 次；新片段续编号，来源快照重发 |
| 试卷 | 模型调 `read_document(文件名, 起始页?, 结束页?)` 读取，单次上限 12000 字 |
| 加工工具 | 讲解 / 类比 / 对比 / 考点分析四个，证据由服务端注入；出题/闪卡/视频**不在聊天里** |
| 引用 | 历史消息的 `file_id` 失效时按文件名在笔记本内修复（后端读历史时做 + 前端兜底）；模型写 `[E n]`，界面显示为 `[n]`；点角标在**右栏打开原文**（PDF 用 iframe 拼 `#page`，DOCX 只给片段 + 新标签）；越界编号在**流式出口直接丢弃**（不再流给前端），`done` 帧带被删的编号；旧数据的裸 `[n]` 只在编号属于本条来源时才链接 |
| 可靠性 | 成功/失败/已中断三种终态都落库；取消留「已中断」并写运行记录；重新生成失败保留旧回答 |
| 超时/重试 | 整轮 240s、首字 90s、分片 90s 不变，但**每次模型调用另有自己的预算**（必填的 `deadline_at`，由调用方给：对话单次流 210s / 加工工具 50s / 复盘 120s / 出题单次 150s、单题总闸 540s / 检索 embedding 30s、入库 120s），每次请求都带与预算对齐的 `timeout`。分类/退避/异常翻译只在 `llm.policy` 一处：429/5xx/超时重试 3 次尝试，4xx 不重试；流式**首字前**可重试、**首字后不重放**。业务层只会看到 `UpstreamError`(503) 与 `DeadlineExceeded`(504)。**契约变更**：非流式 `/chat` 的上游故障从 500 变 503（`docs/archive/spec-r15-unified-model-calls.md` §7 风险 2） |
| 事件 | SSE 每帧 `seq`，`done` 带 `last_seq`；新增 `tool_call` / `tool_result`；前端校验完整性 |
| 长任务兜底（R 线） | R1（外部调用出事务 + `UpstreamError` 503 / `DeadlineExceeded` 504）、R1.5（策略下沉进客户端：`deadline_at` 必填 + AST 白名单挡绕过，`backend/tests/test_client_structure.py` S1–S6）、R2（租约 + 收敛，`kill -9` 后 67 秒自动恢复）、R3（`quizzes.slot` 唯一约束 + 计数改推导，迁移 020 已落地）、R4（优雅关停：取消时按产物行数写终态、`asyncio.shield` 挡第二次取消、`shutdown()` 等 10 秒为上限、`scripts/dev.ps1` 给 15 秒进程级宽限期）均已合并 |
| 学习模式 | A 深度理解 / B 考试专注 / C 日常解释；**目前只改变回答结构**，检索与工具相同 |
| 偏好 | 每 6 个用户回合后台复盘一次；整份 Markdown 存 `preference_docs`（乐观锁 + 游标同事务）；每轮冻结注入 system；无 API/UI，纠错只靠对话；每本复盘游标在 `preference_review_state`。**只记用户显式说过的长期偏好**（照 Hermes 口径，禁止从话题/语气/一次性请求推断），带原话引用；跨会话四组盲评对照见下「数字」 |
| 题目集 | **产物只有一个实体：试题集（`quiz_sets`）**。题库合并成一张 `quizzes`（`set_id` 必填，带可空 `source_chunk_ids` / `source_pages`）；做题走 `POST /api/notebooks/{id}/quizzes/{qid}/submit?quiz_type=`，提交后才回标准答案；`attempt_number` 后端自增；`GET /api/user/quiz-history` 全局统计（正确率按**每题最后一次尝试**，`?user_id=` 被忽略防越权） |
| 试题集状态机 | `pending → running → completed / partial / failed`。`running` 带 60s 租约：心跳 15s 由**独立全局循环**续（与 LLM 调用解耦，单步卡多久都不会被误判），收敛 30s 一轮，把租约过期的卡先**收尾**（题已够数 → completed）再**回收**（→ pending 带 30/60/90s 退避；第 3 次回收判 `interrupted`）；`failed / partial / interrupted` 都能被用户重试，用户点「补全」会把回收计数归零。**三态判定按产物行数**：`COUNT(quizzes)==requested`→completed、`0<x<requested`→partial、`0`→failed（`generated_count` 只是缓存，终态那一次刷成真值）。`status` 只有四条带守卫的写入 SQL（`transition` / `claim` / `reclaim_expired` / `finish_satisfied`），持有者的每一次计数/终态写都带租约令牌 |
| 试题集幂等 | 每道题占一个**逻辑位置** `quizzes.slot`（`0 … requested_count-1`）+ `UNIQUE(set_id, slot)`。「还缺几道」= 空位的补集（`free_slots`），不由任何计数列算，所以重试、补缺额、连点、杀进程都收敛到同一终态且不会多出题（行数上界 `<= requested_count`）。产物行写入带租约条件：**撞槽**返回 `None`（这一位算完成）、**丢租约**抛 `LeaseLost` 立刻停手。`failed_count` 只数「这一次跑失败了几道」，认领时归零 |
| 试题集接口 | `GET/POST /api/quiz-sets`、`GET/PATCH/DELETE /api/quiz-sets/{id}`、`POST …/fill-failures`（补缺额，partial/failed/interrupted 可用）、`POST …/duplicate`（重练：复制题目成新套，不调 LLM）。创建立刻返回 `pending` 实体，生成交给常驻轮询器；`failed` 自动重试 1 次（立刻，只补缺额） |
| 产物区 | 只渲染套卡：灰卡（生成中，带 `已生成 x/y`）/ 完成卡 / 部分失败卡（带「y 道失败」+「补全」）/ 失败卡（原因 + 重试）+ 视频占位。列表 2 秒轮询，全终结即停。点卡进 `/quiz-sets/:id` |
| 试题集页 | `/quiz-sets/:id`：标题可改、按套统计（题数/已做/正确率，另有「N 题判卷中」与「N 题未判」两条分开的提示）、逐题作答。**作答控件按 `quizzes.quiz_type` 分支**（选择 → 选项按钮、填空 → 单行 input、简答 → 4 行 textarea；填空与简答的按钮都写「提交并判卷」，选择题写「提交答案」），不再按有没有选项猜。提交后按 `judge_status` / `judge_verdict` 分三块展示（Q5b + Q5c）：结论行五态（答对了 / 黄色「部分正确」/ 答错了 / 灰色「正在判卷…」 / 灰色「判卷失败」，滞留的 pending 写「判卷可能卡住了」）、`judge_reason` 原文照排、**参考答案只在拿到值时渲染**（选择题永远有，填空 / 简答只有判错才有；判对 / 判卷中时那一对 `<dt>` 整行不出现）。解析只给选择题，且**有结论**才给。判卷失败、部分正确、滞留 pending 都给「重判」按钮，判卷中不给「再答一次」。**详情按题带回 `latest_attempt`**（该用户最后一次**作答**，任意状态；没答过是 `null`；含 `judge_status`/`judge_verdict`/`judge_reason`/`stale`），所以刷新后答过的题仍是已答状态、评价也在、「判卷中」也画得出来；面板在「判卷中 → 结论」之间由组件的同步 watch 换掉（父页 `:key` 不变，组件不重建），页面按 `QUIZ_SET_POLL_INTERVAL_MS`（2s）轮询详情，**只剩滞留 pending 就停** |
| 出题接资料 | 出题请求带 `file_ids`（勾选子集；缺省=全部可用）与可选 `topic`。服务层校验五件事（归属/启用/类别/向量/存在），越权与不存在分别 403/404，非法一律 400 且不回显 id。**课件要求有向量，试卷（exam）不查 chunks**（试卷本来不切块） |
| 题型 | `quiz_sets.quiz_types`（JSONB，库级默认 `["single_choice","fill_blank"]`）是**生成前的输入**，worker 按**绝对 `slot`** 取模轮转（`allowed[slot % len(allowed)]`），所以「勾两种 → 5 题」是 选/填/选/填/选，补缺额时同一个位置仍是同一个题型。三种题型全放行（选择 / 填空 / 简答），默认仍是选择 + 填空。模型给的题与请求不符时**降级不丢弃**（要选择却回 `options=null` → 当填空存；要填空却回了选项 → 当选择存），记 `quiz_type_degraded`。**每道题的题型落在 `quizzes.quiz_type`**（迁移 030，varchar(20) NOT NULL 无默认值）：`fill_blank` 与 `short_answer` 的 `options` 都是 NULL，读时推不出来；值取自「定型之后」的产物（`_settled_quiz_type`），不是照抄请求里那一格 |
| 判卷 | **选择题**当场文本比较（`normalize_answer`），`judge_status='done'`；**填空与简答**提交时只落一行 `pending` 就返回（**Q5c 起异步**，几十毫秒），模型调用排进后台任务（`services/judge_scheduler.py` + `services/quiz_judge_service.py`，`needs_judge = quiz_type != 'single_choice'`），判完在第二个短事务里回写。判卷标准全写在 prompt 里、没有一行代码判数值：参考要点只做参考（方向对即可、不要求逐条对齐）、小细节错只纠正不判错、答案短不判错、数值必须严格相等（`12.5` == `十二点五` == `25/2`，`12.5` ≠ `13`），例外是参考答案为无限小数/位数很多时允许四舍五入（`16.666666…` → `16.7`、`19.79486` → `19.8` 算对，`19.7` 算错）。三档 `correct`/`partial`/`incorrect`：只有 `correct` 是 true，三档落 `user_quiz_history.judge_verdict`（**迁移 032**；`partial` 与 `incorrect` 的 `is_correct` 都是 false，读侧靠这一列分叉），`partial` 的「命中 2/3 条要点，缺：…」写进 `judge_reason`；题涉及数值且**判错**时理由里另缀「数值核对：作答 13 / 参考答案 12.5」（模型给的 `user_value` / `reference_value` 两档都进日志，判对 / partial 只进日志——那行会写出参考答案）。**模型调用在两个短事务之间**（先落 `pending` 行并提交 → 事务外调模型 10s → 第二事务回写结果与 `done`），不占连接池；回写带持有条件 `WHERE judge_status='pending'`，`rowcount=0` 不覆盖别人的结论。坏 JSON 重试一次；429/超时/5xx 落 `failed` + `is_correct IS NULL` + `judge_verdict IS NULL`；**其余异常（代码 bug）同样落 `failed` 并记 `judge_task_crashed`**（否则那片行永远停在 `pending`）。重判 `POST /api/quiz-sets/{set}/quizzes/{qid}/regrade` 是同步的：**先占进程内在途位**（`judge_scheduler.try_claim`，占不到立即 409 且不调模型）再改状态再调模型——CAS 对滞留 `pending` 是 no-op，不能当互斥物；准入放开到 `failed` / `partial` / **滞留 `pending`**（`created_at` 老过 `JUDGE_STALE_SECONDS=60` 且用 DB 时钟算，进程被 kill 的那一轮靠它恢复），新鲜的 `pending` 409，选择题 409，响应带回 `correct_answer` / `judge_verdict`。详情一次查询出**两个投影**：卡片读「最后一次作答」（任意状态，带 `stale`）、统计只读「最后一次已判」，所以正确率不因「正在判」波动；统计报 `judging`（正在判）与 `unjudged`（failed 或滞留 pending）两个数，界面分别显示 |
| 按节分题 | 选题单位从「抽样片段」换成「文档里的节」：`list_sections` 一条只读 SQL 拿 `(file_id, section_idx)` 的块数/字数/首块（**不过滤 embedding**，节是结构不是向量），`sample_section_chunks` 每节取首段 + 中间段当证据，`_plan_section_quotas` 摊配额（每份文件先占 1 节 → 薄弱节上限 `ceil(N/2)` → 等距铺开 → 不够再按 `char_total` 补第 2 题），每节上限 2 题。`prepare_quiz_sources` 改成**先选节、再只对入选的节提炼**：提炼输入随题数走（5–10 段），不随节数走。没有节就退回原路径，一行不改 |
| 薄弱节 | 出题前**现算**（不建表）：`_weak_sections` 按 `(file_id, section_idx)` 聚合错误率，每题只算最后一次尝试、限本笔记本+本用户、只统计本次勾选的文件；`attempted >= 2` 且真的错过才算薄弱。配额里优先占位，上限 `ceil(N/2)`（「一半补弱、一半覆盖」），上限用满后剩余名额只在非薄弱节上等距抽。冷启动（无历史）不是一条 `if`：字符串入参为空就是同一段循环少了元素 |
| 试卷出题 | 试卷不向量化，它的「节」是**页**：`sample_exam_pages` 按 `(file_id, page_number)` 取原文（`f.category='exam'` 写死在 SQL 里），配额与结构路径共用同一个函数；提炼用「阅卷老师」措辞、`chapter` 固定「未标注」、`section_idx` 留 NULL（页级薄弱点留给 Q3）。`_prepare_sources` 不再对 `source != material` 早退 —— 改前试卷的 prompt 落回兜底主题「数据库系统」，出的题与那张卷子无关 |
| 知识点 | 抽样按页码分层（PDF 等分 5 段，DOCX 按 chunk_index）→ 模型提炼 → 落 `quiz_set_knowledge_points`（含 chapter/page），`quizzes.knowledge_point_id` 指向它。**模型用「片段编号」定位**而不是回显 file_id（它没见过 UUID，只能编）。一题一知识点，同点最多 2 题 |
| 知识点归属（P1） | 归属是**笔记本**不是文件：`notebook_knowledge_points`（`UNIQUE (notebook_id, point_key)`，被合并的写法进 `aliases` 并记 `knowledge_point_merged`）/ `knowledge_point_evidence`（一行一个「点 × 块」，换证据按文件删自己的行）/ `notebook_knowledge_extractions`（主键 `(notebook_id, file_id)`，同一份文件在两本笔记本里各有状态）。读侧先比 `chunks_fingerprint` 再按 `status` 短路，指纹不一致一律重提。Q2 的两张旧表 `file_knowledge_points` / `file_knowledge_extractions` **已删**（027，2026-11-27），两个旧 ORM 类同批从 `models.py` 移除。`quiz_set_knowledge_points` 上的冗余列（file_id / section_idx / page / chapter）仍在，P1.5 再收敛成纯推导 |
| 产物质量 | `quizzes.explanation` 落库（生成时已付过 token）；`GET /api/quiz-sets/{id}` 的 `explanation` **只给选择题、且只在已作答时返回**（解析会说答案，作答前给等于泄题；填空 / 简答的 `explanation` 是出题时的评分要点，答过也不给），选择题的解析在提交响应里直接带。`_options_fit_answer` 兜住「正确答案根本不在选项里」：判据是 **`normalize_answer` 后完全相等**（Q5b 从「互为子串」收紧——子串匹配会留下一道点对了也判错的题），不匹配就把这道选择题**降级成填空题**（不丢弃）并记 `quiz_options_mismatch`（比丢弃重问便宜，题还永远可判，也不会让套卡留一个没人补的空位） |
| 降级 | 知识点提炼两次失败 → 跳过知识点、按片段直接出题（`knowledge_point_id` 为 NULL），`error_message` 记「已降级」，套卡照常完成 |
| 出题预算 | `max_tokens=32000`（一次给够，不翻倍）；空正文或 JSON 解析失败同预算重试一次；每次调用记 `quiz_llm_call`（finish_reason / content_len），截断另记事件 |
| 出题 prompt | 片段进 prompt 前截断到 1500 字；要求段按题型分支（选择题：固定 4 个选项、选项与答案逐字相同、不写 `A)` 前缀、「看起来合理但确实错误」的干扰项）；带知识点、支撑片段（含页码）、已出题干（防同批重复）；**不写来源角标**；出处数据照存（`source_file_id`/`source_pages`/`source_chunk_ids`）。**难度这一项没有了**（Q1） |
| 产物区 | 左栏「产物」已从写死占位换成真实题目列表：拉 `GET /api/quizzes`、生成按钮 + 2s 轮询进度、点题做题并显示对错/标准答案/第几次；空态/加载/失败重试都有；视频那一条仍是占位 |
| 做题历史页 | 前端有独立全局页 `/user/quiz-history`（统计卡片 + 难度分组 + 筛选 + 可展开的多次尝试）；入口在账户菜单「做题历史」；`vue-router` 只有两条路由：`/`（工作台）与 `/user/quiz-history` |
| 账号 | 双 token + Redis 黑名单、改密、注销、限流、trace_id |

## 数字

- 后端：默认 `pytest` **593 passed / ~17s**；`-m integration` **395 passed / ~121s**（全绿；Q5b 那批见 `test_q5b_*.py`，Q5c 异步判卷 18 条见 `test_q5c_async_judge.py`）
- 共享库（`192.168.153.129/final_speedrun`）：027 已执行（2026-11-27），`file_knowledge_points` / `file_knowledge_extractions` 已不存在，删前各 0 行，导出在 `backend/.backups/027/`。三张新表与 `quiz_set_knowledge_points.point_id` 都在，重启时的 `create_all` 不会再建出旧表（`models.py` 里已经没有那两个类）
- 共享库：**030 已执行（2026-11-28）**，`quizzes.quiz_type` 现在 `varchar(20) NOT NULL`、无默认值。回填 24 行（15 `single_choice` / 9 `fill_blank`，与「有没有 options」逐行一致），第二次跑 `backfilled=0`。**同一份数据按 `slot % len(quiz_types)` 回填会写错 12 行**（`docs/archive/reports/q4-red-evidence.md` §迁移）。任何直接 `INSERT INTO quizzes` 的代码都必须显式写这一列，否则撞 NOT NULL。回退方法：`ALTER TABLE quizzes ALTER COLUMN quiz_type DROP NOT NULL`（再 `DROP COLUMN`）；否则旧代码（不含这一列的 INSERT）插不进题
- 共享库：**031 已执行（2026-11-28）**，`messages.file_ids` 现在在（`jsonb`，可空，老行全 `NULL`，**不回填**）；`user_quiz_history.judge_confidence` 已删（删前 36 行、该列非空 0 行）。第二次跑报告 `column_added=false` / `judge_confidence_dropped=false`。回退方法：`ALTER TABLE messages DROP COLUMN file_ids` + `ALTER TABLE user_quiz_history ADD COLUMN judge_confidence smallint`（老代码不认这两个变化，回退不影响运行）
- 共享库：**032 已执行（2026-11-28）**，`user_quiz_history.judge_verdict` 现在在（`varchar(16)`，可空，**`NULL` = 这一行还没判出结论**，不给默认值）。回填 37 行（20 `correct` / 17 `incorrect`，只从 `is_correct` 推；`is_correct IS NULL` 的行留 `NULL`），第二次跑 `backfilled=0`。**代价写在这里**：这一列上线之前判成 `partial` 的老行，回填后是 `incorrect`——它们会显示参考答案。回退方法：`ALTER TABLE user_quiz_history DROP COLUMN judge_verdict`（老代码不认它）
- 前端：49 文件 / **445 条**；`vue-tsc --noEmit` 干净；`pnpm build` 通过
- 浏览器用例：
  - `frontend/e2e/quiz-history-verify.mjs` 13 项（做题历史页）
  - `frontend/e2e/quiz-sets-verify.mjs` 29 项（试题集，契约 mock 验全部卡片分支 + 刷新后仍是已答）
  - `frontend/e2e/quiz-gen-materials-verify.mjs` 17 项（出题表单勾资料 + 知识点展示，契约 mock）
  - **`frontend/e2e/quiz-sets-real.mjs` 12 项（真后端 + 真 LLM，零 mock）**
- 真链路实测（2026-11-26，真 embedding + 真 LLM，只勾 1 份课件）：
  - 上传 `Chapter 03--词法分析.pdf` → 58 块，1.6s
  - 出题 2 道 easy：**40.5s 完成 2/2**；知识点 **9 个**，章节名有意义（词法分析程序的输出：记号 / 无符号数的正规文法 / 词法分析程序的实现 / 文法及其形式定义），页码铺开到 1/13/24/36/47；两道题都挂了 `knowledge_point_id`
  - 上一轮失败暴露两个只有真链路能看见的缺陷：预算被思考吃光（`finish_reason=length`、正文 0 字）、模型回显它没见过的 `file_id` 只能编（9 条知识点全被过滤）
- 真链路实测（2026-11-25 晚，API 层）：
  - UI「点生成 × 1 道 easy」：**8.5s** 灰卡 → 完成卡 → 进详情页答题 → 统计变「已做 1 / 0.0%」
  - API `easy × 2`：12.1s 完成 2/2；先错后对 → `attempt_number` 1→2、`accuracy=1.0`
- 偏好 A/B：见 `experiment-report-preference-ab.md`（GLM-4 评分，3.0 → 9.33；口径是手写对照组，不是端到端系统效果）
- 偏好四组对照（真链路，2026-11-30，两轮）：见 `archive/reports/preference-persona-eval.txt` 与 `preference-persona-eval-r2.txt`。第二轮 6 人设（2 方向 × 3 人）× 3 问题 × 4 组 = 72 份回答、18 个配对格，30 分制评分：合计 当场 25.22 / 归来 23.00 / 空白 12.72 / 错配 11.22；格子内配对差值 归来−空白 **+10.28**（16/18 正）、归来−错配 **+11.78**（17/18 正），相对提升 **+80.8%**。**适用边界**：复盘只记用户显式说过的长期偏好，隐式请求（"先别甩公式"）不会落库；两条互斥偏好会被原样记下（乙2 的 2 个负差值由此而来）
- Phase 0 审计复跑：**6/6 通过**，基线 3/6；「材料明写却答没有」0 次（基线 3 次）
- 首字：**2.9–7.7s**（基线 28.8–40.9s）

## 明确没做

- **Q4 只做到这里**：填空与简答的**草稿保存**（要新表）、**判卷队列 / 补判扫描**（Q5c 用后台任务 + 行即载体，没有队列）、**坏题报告入口**（另排一单，也要迁移）、多模态判卷（手写公式/图）都不做。`judge_confidence`（0–100 把握）按「不做分数，只看对错」的结论**不做，这一列已被迁移 031 删掉**（024 建的死字段，从没被读写过；`judge_status` / `judge_reason` 保留）。Q4 留下的两条限制**已由 Q5c 收掉**：重判现在也接滞留 `pending`；判卷失败 / 判卷中的那一屏刷新后能直接看到（详情回 `pending` / `failed` + `stale`）
- **判分口径还剩一件没做**（`ROADMAP.md` 二、「判分口径重做」）：参考要点是生成时一起出的，没有「内部生成、作答前不展示」的独立通道。~~填空/简答同步判卷~~ **已完成（Q5c）**：提交几十毫秒返回 `judge_status='pending'`，模型调用在后台任务里（`services/judge_scheduler.py`），判完写库、详情轮询带回来。~~选择题还是比文本~~ **已完成（Q5b）**：选择题传 `option_index`，后端取 `options[index]` 判、存库与回响应都用这个值（只传文字的老客户端仍走 `normalize_answer` 回退）。数值等价与四舍五入**只在 prompt 里**，没有代码兜底——这是用户明确要的口径（代码判数值要为每种题型各写一套规则），代价是模型换版本时要重跑一遍验收用例看 prompt 是否还管用
- **Q5b 接受的不对称**（写死上线条件）：选择题永远给答案 + 解析，判对的填空 / 简答只有一句评价。同一屏两种信息密度，用户会当成 bug 报；**出现任何一条「答对了却看不到答案」的反馈，就加「看参考答案」按钮，不等攒量**
- **结构线已落地 S1–S3**：DOCX/Markdown/TXT 按大纲级别 / `#` 切节（迁移 021），PDF 按结构树 / 书签给页贴节（S3）。PDF 的节**精度只到页**：文本型教材里「一页两个小节」认不出（语料里唯一密集分节的那份是扫描件），要做得按 bbox 把页内切开，等真有文本型教材再开单
- **难度这条链路已删（Q1 c3）**：请求字段、prompt 里的档位段、`_DIFFICULTY_DESCRIPTIONS`、GLM-4 二次校验（含它的独立端点与 60s 预算）全部移除；`quiz_sets.difficulty` / `quizzes.difficulty` 两列留着（新行写 NULL，装着历史值）。老客户端多传 `difficulty` 不 422，只是被忽略
- **017 未执行**：旧表 `material_quiz` / `past_exam_quiz` / `quiz_generation_job` 与两个旧 FK 列都还在（016 只做加法）。旧生成端点保留并内部转发到试题集，标注 deprecated
- **问答范围的边界**（2026-11-28，迁移 031 后只剩一条）：① ~~重新生成的范围跨刷新会丢~~ **已修**——范围落在 `messages.file_ids`，刷新后历史接口带回来，重生成用库里那份（见上表「检索范围落库」）；② 选择器只列课件，所以「部分选」时试卷名单也会一起收窄（`list_exam_files` 跟着 `file_ids` 走），这是设计如此：用户说「只在这些资料里问」，就别把别的卷子塞进 prompt
- 讲解视频（产物区视频条目仍是占位）；Docker/CI；评测固化（P50/P90、失败率）
- 自适应难度（C²）：按套统计已可用（`stats` 里有 accuracy），选题策略未写
- ~~本地化形态（SQLite/去 Redis）~~ **已完成（2026-12-02）**；多租户仍未做（见 ROADMAP「本地化链路」一行）

## 文档地图

| 文档 | 性质 |
|---|---|
| `STATUS.md` | **当前事实**，改动后优先更新这里 |
| `PRODUCT.md` | 产品定义（目标口径，不是现状） |
| `../CONTEXT.md` | 术语表（资料、证据、产物、偏好、笔记本） |
| `ROADMAP.md` | 唯一待办台账与当前路线 |
| `prototype/` | 界面静态原型（假数据，不参与构建与测试） |
| `简历故事.md` | 项目故事、证据成色与面试口径（2026-11-29 重写） |

## 当前路线（2026-11-25 重估完成）

按 `ROADMAP.md` 一、2026-11-25 重新评估结论，共 8–9 天：

1. **A. 整理现有故事**（1.5 天）：文档/可讲形态，把首字 29–41s → 3–8s、6/6 的证据固化；
2. **C. 偏好学习验证**（2 天）：A/B 实验 + 可复现数字；
3. **C². 自适应难度**（1.5 天）：出题系统感知学习水平；
4. **B. 题目集功能**（3–4 天）：完整产物管线。

交付三个可讲点：对话系统（首字/准确率）、偏好学习（实验验证）、出题系统（自适应难度）。

