# 路线图与待办

> 这份文件是本项目的**唯一待办台账**。新会话接手前先读这里，不要凭记忆推断进度。
> 当前能力与数字以 [STATUS.md](STATUS.md) 为准；本文只放“接下来做什么”和“为什么不做”。
> 最后更新：2026-11-28（问答范围落库：迁移 031 加 `messages.file_ids`、删 `user_quiz_history.judge_confidence`）

---

## 一、当前路线

| # | 事项 | 状态 | 交付/验收 |
|---|---|---|---|
| **混合检索（问答链路）** | ✅ 完成（2026-12-04） | 检索端口加 `query_text`：非空时多跑一条关键词腿（`storage/vector_store/bm25.py`，中文按字符二元组、`b=1.0` 全额长度归一）并与向量路做 RRF 融合；为 None 时行为与改造前逐字一致。`score` 仍是余弦（前端标的是「相似度」），顺序由融合决定。评测集 438 个知识点：Hit@5 **43.4% → 65.1%**、MRR 0.299 → 0.491，配对检验 109 条不一致、102 条变好（p<0.0001）。报告 `docs/archive/reports/recall-eval.md`。**没做的**：重排（双路装上后只多 2 点且不显著，且 +2.7s 延迟）、术语表（配方验证过，查询改写未做）。PG 那条补了契约用例 `test_vector_store_contract.py::test_hybrid_search_demotes_fragment_and_keeps_cosine_score`，已在虚拟机真实库上跑过（integration 395 全绿） |
| **已修：本地模式历史 500** | ✅ 2026-12-04 | `messages.sources` 用原始 SQL 读回是 JSON 字符串（SQLite 无 jsonb、asyncpg 的 jsonb 也回 str），`_heal_sources` 把它当列表遍历 → 聊过一轮带 sources 的问答后，再打开该笔记本 `GET …/messages` 500。读历史时统一 `_as_json_value`（`sources` / `stages` / `selected_tools`），坏 JSON 原样返回。用例 `tests/test_json_column_read.py`（4 条） |
| **已删：孤儿组件 `SourceList.vue`** | ✅ 2026-12-04 | 对话页早已不挂载它（引用改成正文 `[n]` 编号链接），只有 4 条测试在维护。它显示的相似度百分比与混合检索的排序不再等价，留着会误导下一个接手的人。组件与其专属用例一起删，保留一条 MessageList 用例钉住「面板不会被加回来」。前端 449 → 445 |
| **后端按模块纵切** | ✅ 完成（2026-12-06） | 40 个文件从 `api/`、`services/`、`storage/` 搬进 `modules/<域>/{api,service,repository}.py`，每域自带三层；搬空的 `api/`、`auth/` 包已删，`services/time_text.py` 提到根、auth 常量并进 `modules/auth/__init__.py`。import 改写用 **AST 定位 + 只重写那几行**（第一版用正则，把 `from services import X as module` 的别名丢掉，49 处 NameError，已整条丢弃重做）。护栏同步：扫描范围加 `modules/`，`repository.py` 视为 SQL 合法落点。验证：默认 593 / integration 395 / 前端 445，与重构前一致 |
| A | 整理现有故事 | ✅ 完成（2026-11-29 重写） | `docs/简历故事.md`：主张改为「让模型的输出可交付（快 / 忠实 / 一致）」，覆盖 S/P/Q 三线；首字用区间 29–41s → 3–8s，旧「快 92%」缺前后配对数据、不对外；Phase 0 6/6 的口径与追问答案保留 |
| **偏好学习四组对照（真链路）** | ✅ 完成（2026-11-30，两轮） | 报告 `docs/archive/reports/preference-persona-eval.txt`（第一轮）与 `preference-persona-eval-r2.txt`（第二轮），脚本 `backend/scripts/persona_eval/`。**第一轮** 2 人设 × 2 问题 × 4 组：两两盲评 7 组可判配对全胜，绝对打分 4.50→7.75（10 分制）。**第二轮** 扩到 6 人设（2 方向 × 3 人）× 3 问题 = 18 个配对格、72 份回答，评分刻度放宽到 30 分制，5 个人设由子代理并行跑：合计 当场 25.22 / 归来 23.00 / 空白 12.72 / 错配 11.22；**格子内配对差值** 归来−空白 **+10.28**（中位 +12.5，16/18 正）、归来−错配 **+11.78**（17/18 正），相对提升 **+80.8%**。**附带发现**：第一版话术全是隐式请求时复盘文档是空的（口径照 Hermes 只记显式长期偏好，不是 bug）；乙2 的文档把两条互斥偏好原样记下（"先给公式"与"先列要点"），注入后互相牵制，是 2 个负差值的来源。生产代码一行未改，默认套件仍全绿 |
| **SQL 出 service（存储解耦）** | ✅ 完成（2026-12-01） | `services/` `workers/` `parsers/` `preferences/` 里的 SQL 字符串归零（AST 口径 136 → 0），全部搬进 `backend/storage/*_repository.py`（9 个仓库，方法首参 `session`、调用方管事务）；PG 专有写法收进 `storage/dialect.py`（`now()` / `make_interval` / `ANY(array)` / `-infinity` / `SKIP LOCKED` / `EXTRACT(EPOCH)` / `ILIKE` / `::` 强转），PG 渲染逐字不变。护栏 `tests/test_storage_sql_structure.py`：扫 AST、台账只减不增（现为空）、`storage` 不许 import `services`、业务层不许 import `dialect`。验收：默认 **551** / integration **394**，与改前一致 |
| **本地化链路** | ✅ 完成（2026-12-02） | 四步全部落地：① SQL 双方言（单一 SQL 源 + 绑定规范化），② 向量检索加 `LocalVectorStore`（numpy 余弦，与 pgvector 二选一），③ 缓存内存替身 + 本地免登录（`auth/gate.py`），④ 一键启动 `scripts/local.py` / `start-local.cmd`。模型 key 不再写死在 `.env`：新表 `app_settings`（迁移 033）+ `GET/PUT /api/settings/models`，界面「模型设置」两组分开填，永不回显明文。验收：无 key 也能起服务、填完立刻生效、重启仍生效；默认 581 / integration 394 / 前端 448 / 浏览器用例 12 项 |
| **SQL 双方言（PG / SQLite）** | ✅ 机制完成（2026-12-01），向量检索待做 | 施工单 `docs/archive/spec-sql-dialect.md`（三方辩论后选「单一 SQL 源 + 绑定规范化 + 双引擎 canary」，不是两份完整 SQL）。模型三类型可移植、引擎按 URL 分叉、连接级 UUID/datetime 规范化、9 类 PG 构造改写。验收：默认 **555**（551 + 4 条 SQLite canary）、integration **394**。**未完成**：`<=>` 的 Python 余弦实现、模块级 SQL 的惰性渲染、`CAST(uuid AS text)` 形态统一 |
| C | 偏好学习验证 | ✅ 完成（口径有限） | `docs/experiment-report-preference-ab.md`：GLM-4 评分 3.0 → 9.33；**对照组是手写样本，不是端到端**，边界写在报告里 |
| B | 题目集功能 | ✅ 完成（2026-11-25） | 已升级为**试题集模型**：`quiz_sets` 唯一产物实体 + 合并后的 `quizzes` + 集中状态机 + 7 个接口 + 常驻轮询/启动扫描/自动重试一次 + 产物区四态套卡 + `/quiz-sets/:id` 做题页。真链路 8.5s 出题并完成答题 |
| 出题接资料 | ✅ 完成（2026-11-26） | `file_ids` 勾选 + 五重校验；页码分层抽样；知识点落表（片段编号定位）；一题一点；预算 32000；降级不崩。真链路 40.5s 出 2/2、9 个知识点 |
| **问答接资料** | ✅ 完成（2026-11-28） | `ChatRequest.file_ids` → `AgentState.file_ids` → 预检索 + 补搜 + `list_exam_files` 三处同一范围；省略/空数组折成 `None`（= 全部）；越权/停用/不存在**开流前 404**（不回显 id）；前端静态范围标签换成资料选择器（只列课件，全选/全不选/部分选）。验收 8 条见 `backend/tests/test_qa_file_scope.py`（13 条纯内存 + 3 条真库）与 `frontend/src/tests/chat-file-scope.test.ts`（10 条） |
| **问答范围落库** | ✅ 完成（2026-11-28，迁移 031） | 范围跟着那条提问进库：`messages.file_ids`（jsonb，可空，`NULL` = 全部，**老行不回填**）。写侧 `write_turn` 落提问行；重新生成不新增提问但把范围改成这一轮的。读侧 `GET …/messages` 回带，前端 `Message.fileIds` 从它来，**刷新后「重新生成」用库里那份**，不再退回「全部」。越权闸门没挪位置：历史回来的 `file_ids` 同样开流前校验，文件被移除后重跑 404。验收 8 条见 `backend/tests/test_message_file_scope.py`（8 条纯内存 + 4 条真库）与 `frontend/src/tests/chat-file-scope.test.ts`（13 条）；红→绿 `docs/archive/reports/msg-scope-red-evidence.md` |
| **死字段 `judge_confidence`** | ✅ 删掉（2026-11-28，迁移 031） | 024 建的 `user_quiz_history.judge_confidence` 从没被读写过（用户口径：不做分数，只看对错）。031 `DROP COLUMN IF EXISTS` + `storage/models.py` 同一行删掉（否则 ORM 的 INSERT 会带上不存在的列）；`migrations/024_judge_status.py` 冻结不动。`judge_status` / `judge_reason` 一行没改 |
| **R1–R5 长任务兜底** | 🟡 R1 ✅ / R1.5 ✅ / R2 ✅ / R3 ✅ / R4 ✅ | **R1** 外部调用出事务 + 调用边界（`UpstreamError` 503 / `DeadlineExceeded` 504）；**R2** 租约+认领+心跳+常驻收敛（`kill -9` 后 67 秒自动恢复）；**R1.5** 策略下沉进客户端（`deadline_at` 必填 + AST 白名单挡住绕过 SDK）；**R3** slot 唯一约束 + 计数改推导（已合并，迁移 020）；**R4** 优雅关停（取消按产物行数写终态 + `shield` 挡二次取消 + `shutdown()` 10 秒上限 + `dev.ps1` 15 秒进程级宽限）；**R5** 维护任务模板（并进 S3，不单独开）。方案 `docs/archive/plan-task-reliability.md` |
| **S 结构线（数据进来）** | 🟡 S1 ✅ / S2 ✅ / S3 ✅ / S4 排队 | **S1** DOCX/Markdown/TXT 结构化切分（迁移 021，块 400/120/0 + 句末对齐，已合并）；**S2** 抽图挂页码（迁移 023 `page_images`，三路线 + 两过滤，831 页 → 652 张 / 14.84MB，源文件 15.3%，接口 `GET …/page-images`）；**S3** PDF 结构提取（`docs/archive/spec-s3-pdf-sections.md`）：结构树 → 书签 → 无 三档，节只给块贴标签、**切点一行不改**（30 份语料 1845 块逐块零差异），`structure_source` 落 `tree`（18 条）/ `toc`（1 条）/ `none`（11 条），PDF 的 `chunker_version` 写 3，老文件不回填；**S4** 老数据重切（原 R5 的维护模板并进来，选片条件 `pdf AND chunker_version<3 OR 非 pdf AND chunker_version<2`）。**PDF 结论**：业界也只做到「这是不是标题」，层级靠书签/编号/字号 |
| **Q 出题线（题目出去）** | ✅ Q1 完成（c1–c8） | **Q1** 出题重设（施工单 `docs/archive/spec-q1-quiz-redesign.md`）：c1 迁移 022 三列、c2 判分归一化、c3 **删掉难度**（不是降级）、c4 题型是「允许哪些」（按绝对 slot 轮转 + 不符降级）、c5 按节分题 + 试卷接资料（A6 真链路：8 节出 5 题落在 5 个不同节）；c6 重复题重问一次、c7 薄弱节（优先占配额 + 上限一半）、c8 产物质量（干扰项要求 / 解析作答后才给 / 选项可判性守卫）。施工单 `docs/archive/spec-q1-quiz-redesign.md` 待合并后移进 `docs/archive/`。**与 S 线并行**，接口见 `docs/interface-chunks-to-quiz.md` |
| C² 自适应难度 | 🔁 已由 Q3 重新定向 | 难度选择已在 Q1 删除，C² 的旋钮不存在；目标（按用户表现调整出题）由 **Q3 错题驱动复习**承接 |
| **Q 线剩余** | 🟡 Q0 ✅ / Q2 ✅ / **P1 ✅** / **P2 ✅** / Q3 ✅ / Q4 ✅ | **Q0** 判卷口径（`is_correct` 可空 + judge 三列 + 统计只算已判，迁移 024）；**Q2** 文件级知识点（懒提炼 + 缓存，迁移 025，57 页课件 5 段→24 条、441 页教材命中 9/9 有正文页）；**P1** 知识点升到笔记本级（迁移 026 建三张新表 + 搬数据，027 删两张旧表，`storage/models.py` 两个旧 ORM 类同批删除；**已完全收尾**：027 于 2026-11-27 在共享库连跑两次，第一次删 0 行的表、第二次 `dropped=[]`，新库 `create_all` 不再建旧表）；**P2** 试卷变题库（施工单 `docs/archive/spec-p2-exam-bank.md` v8，迁移 028：多模态切题 → `exam_questions` / 逐页 `exam_page_extractions`（含 questions jsonb）/ 闭集分类 `exam_classifications`；出题按文件分「按题 / 按页」两条路；真卷 eval 见 `docs/archive/p2-exam-split-eval.md`）。**已知局限**：答案卷与真卷结构同构、没有身份闸门，会被切成题；个别页视觉返回空正文时整卷不落结论（`exam_layout` 留 NULL，下次再试）；**Q3** 错题驱动复习（答错题 → 题干向量 → 同节相近块 → 出题；连对 2 次移出）；**Q4** 简答 + 判卷（同步，迁移 030），草稿与异步队列按施工单 §9 不做。计划 `docs/archive/plan-q-side.md` v3.2 |
| **债务：迁移测试会重放历史迁移** | ⏳ 已知（Q4 又踩一次） | `016` 在 `030` 之后不再可重复执行（它搬题时不带 `quiz_type`，撞 NOT NULL）。Q4 已让它先问列在不在、用同一「有没有 options」判据补值。下次加列还会踩，根因是「迁移测试把历史迁移当常规测试跑」 |
| **已修：判卷理由出现「。。」** | ✅ 2026-11-28 | 真链路验证发现：模型 `reason` 自带句尾「。」，代码又拼一个。`_join_sentences` 先剥句尾再拼 |
| **债务：`point_key` 挡不住加词变体** | ⏳ 已知 | 实测多出来的点里有近义双写：「调度算法评价指标」/「调度评价指标」、「上下文切换」/「上下文切换开销」。归一化只做全角/大小写/标点折叠，挡不住加词 |
| **债务：限流桶 60 次/分钟/用户** | ⏳ 已知 | 真链路验证时用 200ms 轮询把额度打光，GET 与 POST 一起 429（被拒的提交没落行）。前端 2s 轮询正常，但这个桶与提交、其它界面请求共用，余量不厚 |
| **已修：知识点提炼被批级上限腰斩** | ✅ 2026-11-28 | 真链路验证发现「16 个候选只留 6 个」。根因不是去重，是 `POINTS_PER_BATCH = 6` 写死：注释的理由是「一批 4000 字 ≈ 3 个 1500 字的片段」，而 `CHUNK_SIZE = 400`，一批其实约 10 个片段 → 模型按 prompt 给 ~16 个合规候选却被砍 62%，一份单批课件整份只剩 6 个点，Q3 的选点几乎没有余地。改成按片段算：`min(POINTS_PER_BATCH_MAX=20, POINTS_PER_FRAGMENT=2 × 模型答到的片段数)`。**实测**（`docs/archive/reports/points-cap-measure.txt`）：8 块的 docx 6→16 个点，覆盖章节 0..5→0..7；单块 PDF 不变（2→2）。分子是「答到的片段数」不是「本批块数」——后者会允许「只答 3 片段却留 20 点」，与 prompt 冲突 |
| **已修：历史表「最后一次」徽标挂在最早一次上** | ✅ 2026-11-28 | `QuizHistoryTable.vue` 用 `idx === allAttempts.length - 1` 判断，而数组是新→旧排序，所以徽标一直挂在最早那次。改成 `idx === 0` |
| **债务：判卷失败那一屏刷新后不可达** | ✅ 已修（2026-11-28，Q5c） | 详情原来只回已判作答（024 口径），刷新后重回答题表单、「重判」按钮消失。Q5c 把 `_latest_attempts` 改成**两个投影**（卡片读「最后一次作答」任意状态、统计只读「最后一次已判」），`pending` / `failed` 现在都在 `latest_attempt` 里，还带后端算的 `stale`（滞留 60s 后可重判） |
| **债务：降级路径变差一档** | ⏳ 已知 | 文件级提炼全失败时（扫描件/gave_up），DOCX 的所有片段同属一个 unit → 只提炼 2 个点 → 最多 4 题、卡片 partial。真链路要「选中的文件全部提炼失败」才踩到 |
| **债务：同名点跨文件会合并** | ⏳ 设计如此 | 同一概念在两份资料里名字不同 → 变成两个点；名字相同 → 合成一个点，于是「每份文件都有题」可能被打翻（主证据块落在哪份文件由 uuid 排序决定） |
| **债务：`_support_evidence` / `_plan_quiz_sources` 只服务降级路径** | ⏳ 保留 | 删掉就得连「按套抽样提炼」整段一起删（约 400 行 + 20 条用例），而那是 gave_up/扫描件唯一兜底 |
| **债务：028 的迁移测试会把 029 删的列加回来** | ⏳ 已知 | 全量跑一次 integration，共享库就回到「028 与 029 之间」的中间态；已在 028 用例末尾 `DROP COLUMN IF EXISTS` 还原，但根因是「迁移测试会重放历史迁移」，下次加迁移要留意 |
| **决策理由：坏题报告入口降为观察项** | ✅ 已定（2026-11-28） | 用户判断「既然填空简答都走 AI 判卷，坏题报告就没必要了」。**但这是两件事**：AI 判卷治的是「判错」，坏题（题干有歧义 / 参考答案本身错 / 选项重复）AI 救不了，反而会照着错的参考答案判。降为观察项的真实理由是「坏题实际发生率没测过，不值得先加一列 + 按钮」，不是「AI 判卷替代了它」。要重启这条，先看「同一知识点连续被判错」的分布是否集中 |
| **决策理由：判分口径不单开一单** | ✅ 已定（2026-11-28） | 用户判断「这个问题的 1 随填空接入 AI 会自然消失」。准确的说法是：填空接入 AI 之后，「填空走文本比较导致 `1/2` 与 `0.5` 判错」这个缺口就没了，所以不需要一个叫「判分口径重做」的独立单。**它不是自动消失的**——当时需要改 `needs_judge` 那一行，最终作为 Q5 第 1 步落地（`quiz_type != single_choice`） |
| **已修：`docs/简历故事.md` 已过时** | ✅ 2026-11-29 重写 | 上一版只写 2026-11-25 的**链路重设**，S/P/Q 三线全没进去。重写后按「快 / 忠实 / 一致」重讲，删掉四条错误引用（零引用的 `compose_chain`、「取消 2000 字截断」、工具位置、`test_integration.py` 的旧语义），函数名改写成行为描述；保留起点叙事（28.8–40.9s、3/6、材料明写 3 次）、Phase 0 六用例、十条追问。**口径修正**：旧「首字快 92%」是拿区间两端相除，仓库里没有每用例配对数据，对外改用 29–41s → 3–8s |
| **债务：知识点清单每次打开都排一次分类任务** | ⏳ 待判断 | 早退是两条查询、很快，但面板被反复打开会一直 `create_task`；要不要加「本进程刚排过」的节流留给下一单 |
| **环境债：VM 时钟漂移** | ⏳ 需在 guest 里修 | 共享库所在 Ubuntu 的 `.vmx` 原为 `tools.syncTime = "FALSE"`，VM 关机期间钟不走（实测落后宿主 37882 秒）；guest 里 open-vm-tools 未运行（`vmrun checkToolsState` 返回 unknown），改 `TRUE` 后不生效。修法：guest 里装/起 open-vm-tools，或跑一次 `ntpdate`。已改 `TRUE` 并备份 `.vmx.bak-timesync`。影响：所有「DB 钟 ↔ 宿主钟」混比的断言都会假红（`test_notebook_archive` 曾因此长期红，已改成比宿主钟） |
| **问答按资料限定** | ✅ 完成 | `ChatRequest.file_ids` 贯通到 `AgentState`，预检索 / 补搜 / `list_exam_files` 三处同一范围；越权在 `prepare` 开流前 404；前端 `FileScopePicker` 替掉静态标签。**范围落库见上一节「问答范围落库」**（迁移 031，刷新后不再退回「全部」） |
| **Q4 简答 + 判卷** | ✅ 完成 | 施工单 `docs/archive/spec-q4-short-answer.md`（v2）。放行 `short_answer`、迁移 030 落 `quiz_type`、提交后**同步判卷**（两个短事务，模型调用在事务外）、`failed` 可 claim-first 重判、聚合处标「N 题未判」 |
| **Q5c 判卷异步化** | ✅ 完成（2026-11-28） | 施工单 `docs/archive/spec-q5c-async-judge.md`（v2）。提交落 `pending` 就返回（几十毫秒），模型调用排进后台任务（`services/judge_scheduler.py`）；详情一次查询出**两个投影**（卡片 = 最后一次作答任意状态，统计 = 最后一次已判），统计口径不因「正在判」波动；`judging` / `unjudged` 两个计数分开；互斥物是进程内在途集合（CAS 对滞留 pending 是 no-op）；关停 `drain_judge_tasks()` 排在 `close_db()` 之前；前端三态面板 + 复用 `QUIZ_SET_POLL_INTERVAL_MS` 的轮询（停止条件含 `stale`）。验收 24 条：`backend/tests/test_q5c_async_judge.py`（18 条，含 #1–#17、#22）+ `frontend/src/tests/quiz-set-judge-pending.test.ts`（8 条 = #18–#21）+ 两套全量 + 浏览器用例 `e2e/quiz-set-judge-pending-verify.mjs` |
| **Q3 按知识点选点** | ✅ 完成 | 施工单 `docs/archive/spec-q3-point-selection.md`（v5）。选点单位从「节」换成「知识点」，**所有约束都是乘性因子、没有硬拦**：`weak × decay(套龄) × exposure(曝光) × topic × 0.25^点内 × 0.5^文件 × 0.5^节超2题`。删掉 9 个旧函数与 4 个常量，净减 257 行 |
| **S5 试卷退出出题** | ✅ 完成 | 施工单 `docs/archive/spec-s5-exam-out-of-quiz.md`（v2）。出题只剩课件一条路；试卷切成题后只挂到知识点当**参考题**（只读）。删 `past_exam` 出题路径 + 迁移 029 删两列 + 分类改「打开知识点清单懒触发」+ 存量脚本 `scripts/backfill_exam_bank.py` |
| **已知缺陷：选节是确定性的** | ⏳ 待修（约 1 小时） | `_plan_section_quotas` 全仓无 `random`，等距取节 → **同一份资料、同样题量、同样历史，两次出题选的节完全相同**（实测两套 chapter 分布一致）。薄弱节（Q1 c7）的门槛 `attempted>=2` 在 3 题/8 节的套卡上不可达，救不了。建议改「未测节优先」：优先选还没出过题的节，再按等距补 |

### 试题集实现后仍待用户拍板

1. ~~**出题不读课件**~~ ✅ 已解决（「出题接资料」那一轮接线，证据进 prompt）
2. ~~**`medium` 难度 1/2 失败**~~ ✅ 已消失（Q1 删掉难度整条链路，不再有难度自评与复判）
3. **017 清理未执行**：旧表与两个旧 FK 列还在；旧生成端点保留并内部转发（deprecated）
4. `partial` 是否自动补全：现在只自动重试 `failed`，`partial` 等用户点「补全」

**押后**：视频模板管线（Remotion 商业许可、TTS 成本）、SQLite 全量、云端沙箱/代码生成、询问式联网。

### 代号约定

| 前缀 | 含义 | 现状 |
|---|---|---|
| `A / B / C` | 早期产品线：A 整理故事、B 题目集、C 偏好验证 | 都完成 |
| `C²` | 自适应难度 | 🔁 已由 Q3 重新定向（难度已删，旋钮不存在） |
| `R1–R5` | 可靠性（reliability）：长任务兜底 | R1 / R1.5 / R2 / R3 / R4 完成，R5 并进 S3 |
| `S1–S4` | 结构（structure）：数据怎么进来（切块、抽图、PDF 结构、重切） | S1 ✅、S2 ✅、S3 ✅ |
| `Q1–Q4` | 出题（quiz）：题目怎么出来 | Q1 ✅ / Q2 ✅ / Q3 ✅ / Q4 ✅ |
| `c1–c6` | **某份施工单内部的提交序号**，不是跨单编号 | 每份施工单各自从 c1 起 |

**G 已退休**：早期把「结构切分 + 出题重设」当一个项目，代号 G（generation）；后来拆开，结构那一支改用 S，出题那一支并入 S4。旧文档若出现 G1–G4，按 S1–S4 理解。

---

## 二、当前状态

- 后端默认 `pytest` **468 passed / ~14s**；`-m integration` **285 / ~86s**；前端 45 文件 / **386 条**；`vue-tsc` 通过（P2 之后；P1 收尾时是 457 / 251 / 43 / 366）。
- 浏览器用例：`quiz-history-verify`（13）、`quiz-sets-verify`（29，契约 mock）、`quiz-gen-materials-verify`（17）、`quiz-sets-real`（**真后端 + 真 LLM**，12）、`s2-page-images-verify`（4，契约 mock，页头「第 N 页 · 2 张图」）。
- 真链路：UI 点生成 → **8.5s** 灰卡变完成卡 → 进详情页答题 → 统计更新；API `easy × 2` 12.1s 出 2/2。
- 数据：迁移 020 已在共享库执行（8 套卡 / 24 道题全部拿到 `slot`，不变量 SQL 0 行），旧表旧列一行没删。
- 下一步：**Q4 已落地**（简答 + **同步**判卷 + 重判；迁移 030 给 `quizzes` 加 `quiz_type`，已在共享库执行）。红→绿证据 `docs/archive/reports/q4-red-evidence.md`。施工单原先写的「异步判卷 + 草稿」按 §0.1 砍掉了：判卷走两个短事务 + 事务外的 10s 模型调用，草稿要新表，另排一单。**填空已补进判卷**（见下），剩下的三件在下面第 3–5 条

**判分口径重做（进行中）**：2026-11-28 的结论记在这里避免丢失——

1. ~~填空与简答都交模型判~~ ✅ **已落地**（`needs_judge = quiz_type != single_choice`；选择题仍走文本比较）。参考要点只做参考，**方向对即可**（不要求逐条对齐），**小细节错只纠正不判错**
2. ~~数值规则**交给模型**写进 prompt，不写代码校验~~ ✅ **已落地**；判卷输出带 `user_value` / `reference_value`，落进 `judge_reason`（「数值核对：作答 13 / 参考答案 12.5」）并进日志，便于排查「12.5 判成对」
3. ~~填空/简答改**异步**判卷（提交显示「判卷中」，判完再显示；正确/小错给评价，错误给答案，同一份输出换称呼、不要两次调用）~~ ✅ **已落地**（Q5c，施工单 `docs/archive/spec-q5c-async-judge.md`）：提交几十毫秒返回 `pending`，后台任务判完写库，详情带 `pending` / `failed` / `stale`，前端三态面板 + 轮询换面板
4. 选择题比**选项下标**（`option_index`）；生成时校验 `correct_answer ∈ options`，找不到就丢弃那道题，**不许 `options[0]` 兜底**：**未开工**，现在仍比归一化后的文本
5. 参考要点内部生成但不提前展示给用户：**未开工**（现在是生成时就落 `correct_answer`，作答前不回给前端）

验收用例在 `backend/tests/test_fill_blank_judge.py`（11 条纯函数，含 1 条入口透传；17 条真库）。

---

## 三、不做（已决定，别再加回）

| 条目 | 决定与理由 |
|---|---|
| 偏好设置面板 | 用户不要「自己调」；偏好由后台复盘自动维护，无 API/UI（2026-11-25 上线） |
| 全局搜索 / 学习进度看板 / 闪卡与间隔重复 / 标签体系 | 非主链路，2026-11-18 用户决定删除；闪卡=出题的另一视图，没有 SRS 不成立 |
| `category` 自动分类 | 分类被当成能力边界（「没试卷就不能备考」是错的），已删 |
| DOCX 原文定位 | 格式本身没有字符坐标，不划算 |
| 视频代码生成 / 本地沙箱 | Windows 本地无真隔离；anything2explainer 非商用、Remotion 自动化收费；v1 只做模板渲染（押后） |

---

## 四、已知债务（不打算现在修，但必须知道）

0. **题目生成的真实 LLM 链路没有联网验证**：`quiz_generation_service.generate_quiz_with_verification` 未改，worker 的状态流转用 stub 验过；第一次真跑要人工盯一次（会在失败时写 `error_message` 并置 `failed`，不落半成品题）。
1. **`notebooks.user_id` / `files.user_id` 是用户名 `String(255)`，`users.id` 是 UUID**：两套 id 无外键，靠 username 关联；归属由显式校验保证。改成 UUID 外键要全量迁移。
2. **迁移顺序**：005–009、011（破坏性合表）、012（偏好两表，删旧 `user_preferences`）；新库直接 `create_all`，旧库按序跑，011 前必须备份。
3. **`init_db` 建表锁没有自动化测试**：advisory lock 的验证靠 6 进程竞态 + 4 worker 真启动；改 `init_db` 时手工重跑。
4. ~~**本地化未做**：仍依赖 PostgreSQL + Redis~~ **已做（2026-12-02）**：见「本地化链路」一行；剩下的是多租户。
