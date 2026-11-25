# 路线图与待办

> 这份文件是本项目的**唯一待办台账**。新会话接手前先读这里，不要凭记忆推断进度。
> 押后的事项必须写清「为什么押后」，否则半年后会有人重复决定一次。
> 已完成项与各批次记录已移入 [docs/archive/roadmap-history.md](archive/roadmap-history.md)（2026-11-19 清理）。
>
> 最后更新：2026-11-25
> **当前能力与数字以 [STATUS.md](STATUS.md) 为准**；本文是待办与决策历史，不是现状快照。

---

## 一、当前状态

- 测试：后端默认 `pytest` **271 passed / 7s**（不碰真库），`-m integration` **85 / 19s**，全量 **356**；前端 34 文件 / **259 条**；`pnpm build` 通过
- 主链路：合表（一个笔记本 = 一段对话）、引用 `[n]` + 右栏原文、取消/重新生成落库、端口化（VectorStore / NotebookRepository / Cache）、偏好学习（6 轮复盘 + Markdown + 游标）均已完成
- 真实链路：Phase 0 复跑 6/6、首字 2.9–7.7s；真实 LLM 偏好联调通过（修掉复盘缺 session header 的 400）
- 最大缺口：没有产物管线、没有固化评测数字、没有 CI/本地化形态

---

## 二、候选方向（待重新评估）

> 2026-11-25 用户决定：下一会话先重新评估路线。下表是候选与取舍，**不是已批准排期**；新会话应结合 STATUS 与时间约束重新排序，给出新路线后再开工。

| # | 事项 | 为什么 / 边界 | 代价 |
|---|---|---|---|
| 1 | **评测体系**：18 条黄金用例（材料明写/缺失/跨文件/试卷/越界引用/多轮），指标 = 引用 precision/recall、拒答准确率、「材料有却说没有」次数、首字 P50/P90、token 成本 | 简历需要数字；当前只有一次 6 用例复跑 | 2 天 |
| 2 | **题目集异步产物**：`artifacts` / `artifact_assets` / `artifact_jobs` + 本地 `JobRunner`/`BlobStore`；material 与 past_exam 两种输入模式同一管线；最小 UI（列表/状态/打开/删除/重生成） | 一次把异步状态机、幂等、版本化、对象存储讲全 | 5 天 |
| 3 | **去 Redis + CI**：token 黑名单改 `users.token_valid_after` 列、限流改进程内；GitHub Actions 跑默认/集成（PG service）/前端 | 工程完整度 + 本地化第一步 | 2 天 |
| 4 | **SQLite 全量适配** | 128 处裸 SQL、44 处 PG 专有写法；独立工程，不要和产物绑 | 5–7 天，押后 |
| 5 | 视频模板管线：LLM 出受限 JSON 分镜 → 固定渲染器 → TTS → MP4；不做代码生成 | 先验证画面/许可；anything2explainer 是 PolyForm Noncommercial，Remotion 自动化另有商业许可 | 5–7 天，押后 |
| 6 | 云端沙箱 + 代码生成视频（`Sandbox` 端口） | Windows 本地无真隔离；只放云端；简历亮点是端口+失败分类+预算，不是自研隔离 | 10 天+，非必要不做 |

本轮已完成、不再列入：原文定位地基（`433776f`、`ac0214b`）、测试夹具抽取（`e3e880c`）、健康检查免限流（`05c3d0b`）。明细见 [docs/archive/roadmap-history.md](archive/roadmap-history.md) 末节。

押后项的完整理由见 [docs/archive/roadmap-history.md](archive/roadmap-history.md) 的 §三；本轮新增的「评测优先、视频/沙箱押后」见 §四决策记录 2026-11-25 行。

---

## 三、不做（已决定，别再加回）

| 条目 | 决定与理由 |
|---|---|
| 偏好设置面板 | 用户不要「自己调」；偏好由后台复盘自动维护，无 API/UI（2026-11-25 上线） |
| 全局搜索 / 学习进度看板 / 闪卡与间隔重复 / 标签体系 | 非主链路，2026-11-18 用户决定删除 |
| `category` 自动分类 | 分类被当成能力边界（「没试卷就不能备考」是错的），已删 |
| DOCX 原文定位 | 格式本身没有字符坐标，不划算 |

---

## 四、已知债务（不打算现在修，但必须知道）

**1. `tests/test_integration.py` 的提交边界是坏的**

这个文件被三个并行成员同时修改，最终快照整体进了提交 `44645b5`。后果：在中间提交 `15e4a6b` 上单独跑 `pytest tests/test_integration.py` 会得到 `2 failed`——`api/chat.py` 要 `astream`，而假图 `_FakeGraph` 只有 `ainvoke`。

影响 `git bisect` 与单提交 `git revert`，不影响 HEAD 正确性。已 push，不重写历史。

**2. 会话归属校验曾靠 Redis 缓存（已随 T3 消除）**

旧实现把 `session:{id}:uid` 存在 Redis，Redis 挂掉时 fail-open 放行——这是安全判断而非纯性能，理论上可被利用。T3 之后归属完全由 `messages → notebooks(user_id)` 的外键链在库里判定（2026-11-24 合表后 conversations 层已删除），Redis 不再是归属判据，这一条债务随之消失。

**3. `notebooks.user_id` / `files.user_id` 是 `String(255)` 用户名，`users.id` 是 UUID**

两者仍无外键，靠 username 字符串关联。改造时保留了这一口径（JWT 里就是 username，避免每请求多查一次库），归属安全性由 `notebooks.user_id` 的显式校验保证。若要改成 UUID 外键，需要一次涉及全部查询的迁移。

**4. 迁移必须先于新代码部署**

005 加 `messages.selected_tools`、006 加 `conversations.is_pinned`、007 加 `conversations.archived_at`、008 加消息终态与 `generation_runs`、009 加运行记录的步数、011 合表（**破坏性**：先 pg_dump，再 DROP 领域表重建，保留 users/user_preferences）。新代码的 SELECT / INSERT / ORM 模型都引用它们，缺列直接报错。正确顺序：按编号跑 005–009 与 011，再启动服务。005–009 幂等；011 也是幂等的，但第一次执行会清空领域数据。

**5. 迁移测试不能直接用全局引擎**

`migration.up()` 内部走 `storage.database.get_session`，连接池会把连接绑在当时的 event loop 上；同一进程里后面再跑别的库测试就 `RuntimeError: Event loop is closed`（实测挂掉 `test_file_dedup`）。测试里要 monkeypatch `migration.get_session` 为 `make_db` 的 NullPool 工厂。

**6. `init_db` 的建表锁没有自动化测试**

advisory lock（`storage/database.py`）的验证靠两件事：6 进程在 SQL 层复现竞态、4 worker 真实启动。没有 pytest 覆盖，原因是需要空库——本机 `fs` 无 CREATEDB 权限，`vector` 扩展又不能装进临时 schema（装进 public 后 `create_all` 的 `checkfirst` 会把 public 的表当成已存在而跳过）。改 `init_db` 时请手工重跑这两项。

---

---

## 五、决策记录

| 日期 | 决策 | 理由 |
|---|---|---|
| 2026-11-16 | 问答走 DeepSeek/opencode，向量化留智谱 | DeepSeek 无 embedding 接口，2048 维已写入表结构；问答用 DeepSeek 是因为 GLM-4-flash 的 JSON mode 不稳，会让 LangGraph 节点中断 |
| 2026-11-16 | 会话级请求头用显式传参，不用 ContextVar | 9 个节点里 7 个是同步函数，LangGraph 丢进线程池，`run_in_executor` 不复制 ContextVar，隐式注头会静默失效 |
| 2026-11-16 | 工具内用 ContextVar 传会话 id | set 与 get 都在 `execute_tools` 同一线程内，没有跨线程跳转，安全 |
| 2026-11-17 | 维度选 1024 + 普通 hnsw 索引（未实施） | 2048 超 pgvector 索引上限 2000；halfvec 绕过会让 `::halfvec` cast 渗进所有检索代码，漏一处就静默退化为顺序扫描 |
| 2026-11-17 | 图不挂 checkpointer，历史从 `messages` 表重建 | 两存必错：`add_messages` 会把重建的历史当新消息追加（实测 2 条变 6 条）；单一上下文来源也让多轮行为可测 |
| 2026-11-17 | 历史按 token 预算截断（默认 6000，至少保留最近 4 条） | 首字延迟随 prompt 长度陡增；下限防止单条超长消息把历史切成 0 条 |
| 2026-11-17 | 会话标题取首条用户消息前 20 字，不调 LLM | 标题只用于列表辨识，多一次 LLM 调用换不来价值 |
| 2026-11-17 | 不加 `category` 自动分类，直接删掉该概念 | 分类被当成了能力边界：「没有试卷 PDF 就不能帮你备考」是错的，课件里本来就有考点 |
| 2026-11-18 | 文件勾选走「笔记本级持久化」，不改回「请求传 file_ids」 | 查了官方说明：[Gemini Notebook 帮助页](https://support.google.com/notebooklm/answer/16179559) 写明「Select which sources in your notebook the model should use to answer your questions」，即勾选是**笔记本内的来源选择**，不是每次提问的临时参数。另有第三方 PC 实测（[probefolio 2026-10-11](https://probefolio.com/articles/notebooklm-source-bulk-delete/)）证实「全部取消勾选不会删除资料，勾选解除 ≠ 删除」。技术上还有一条：请求传参会在 `file_ids: []`（一个都没）与字段缺失（全部都要）之间留歧义，而那正是本项目最早踩过的 bug | 
| 2026-11-18 | 勾选状态是否跨会话持久，**未验证** | 官方文档没写；第三方文章用「一時的に」暗示临时性，但那是作者措辞不是官方行为。不猜 |
| 2026-11-18 | **整轮问答一次入库，取消 = 本轮不留痕** | 旧实现「提问先落库、回答流结束后写」导致取消后历史里剩一条没人回答的提问。一次事务让「要么全在、要么全不在」成为实现保证而不是补救逻辑；副作用是取消连提问也不留，与参考产品一致（用户确认这是产品定义，不是缺陷） | **已被 ADR-002 取代（2026-11-22）：改为渐进落库，取消留「已中断」痕迹、可重试。** |
| 2026-11-22 | **有界工具循环 + 渐进落库**（ADR-002） | 模型可在生成途中调用加工工具（步数上限 3）；提问先落库、回答流式更新、终态三选一；工具走 LangChain 协议（探针已验证网关流式 tool_calls）；图状态只做工作集，生命周期与恢复用自己的运行记录。 |
| 2026-11-18 | **重新生成从库里取提问，忽略请求体 `message`** | 用请求体重跑会让历史里多出一条重复提问；从库里取才能保证「一次提问一条记录」。代价是 `message` 仍必填（`min_length=1`），前端传原文即可 |
| 2026-11-18 | **重新生成的落库仍在流结束之后** | 删旧回答与写新回答同一事务；取消时整段不执行、旧回答原样保留。与「取消不留痕」同一套语义，不引入第二套规则 |
| 2026-11-18 | **会话排序规则只在后端一处** | `is_pinned DESC, last_message_at DESC NULLS LAST, created_at DESC`。前端加载时信任后端顺序，只有本地变更后才按同一口径重排 |
| 2026-11-18 | **复制 / 导出只取消息正文，不取 DOM** | 从 DOM 抄会把「知识点」「检索到的相关片段」的标签文字一起带出；导出同理只带正文，不带来源与工具 |
| 2026-11-18 | **触控放大只写在 `@media (pointer: coarse)`** | 桌面保持现有视觉密度；用 padding / 伪元素扩命中区，不把列表行整体拉高。教训：折叠标题不能用负 margin 偷高度——看着 44px 实际下半截被盖住，点不到 |
| 2026-11-19 | **先做甲轨（非 agent），乙轨暂缓** | 用户决定：外壳补好再动 agent。基线证明写入语义可靠、证据链断裂——先补外壳不阻断后续 |
| 2026-11-19 | **job 化必须等 ADR-002**（ADR-002 已实现，2026-11-25 起可做） | 曾有过「趁重构前先做」的想法，被代码证据否掉：取消语义挂在生成器尾部（`chat_service.py:845`）、token 帧无 seq（`events.py:80`）。先做等于按旧帧契约签字 |
| 2026-11-19 | **god-node 排名不能用来衡量夹具收敛** | 夹具抽取后重跑 graphify，前 10 仍有 5 个是 `headers_for`/`cleanup_user`/`make_db`/`make_client`/`unique_user`。这是必然的：它们被每个测试使用，度数高；该指标数的是边数，不是重复代码。判断夹具是否收敛要看「实现份数」与「作用域是否写明」，不看排名 |
| 2026-11-19 | **集成测试不与宿主时钟比较** | `test_unarchive_sets_archived_at_back_to_null` 曾因「PG 在虚拟机、比宿主慢 1226 秒」而红，代码其实是对的。改为与库自己的 `now() AT TIME ZONE 'UTC'` 比（阈值 60s）；裸 `now()` 的 +08 偏移仍会被抓住。跨时钟断言是环境噪声，不是被测性质 |
| 2026-11-19 | **夹具抽取的收益是结构，不是行数** | 原计划写「减 800–1200 行」，实测 **+127**：重复实现净减 217，但 conftest 247 + 专属夹具 96 + 拆分后的 import 开销。教训：行数是结果不是目标；这次买的是「一份实现 + 作用域写清 + 1576 行拆开」，行数没降也要如实记 |
| 2026-11-19 | **测试默认不跑 integration** | 原先「全绿」把两件事混成一件：真跑过的单元用例，和因连不上库而 skip 的集成用例，退出码都是 0。现在默认命令固定 `-m 'not integration'`，要真库必须显式 `-m integration`。这样「默认绿」至少证明跑过 |
| 2026-11-19 | **注销是硬删除，不做软删/恢复期** | 用户决定：注册没有门槛，账号删了就删了。级联显式删除（messages → conversations → notebook_files → chunks → files → notebooks → user_preferences → users），事务提交后再删磁盘；同名重注册时清掉 `deleted_user` 标记 |
| 2026-11-19 | **账号级失效用 Redis 标记 + 浮点 iat** | 删号/改密要立刻废掉所有已签发凭据，而 access 无 DB 校验、refresh 能在 7 天内续发。故用 `deleted_user` / `pwd_changed` 两个 7 天标记，鉴权依赖与 `/refresh` 共用 `check_account_state`。`iat` 用带小数的 epoch 秒——整秒分不清「先签发、后改密」。副作用：升级前无 `iat` 的 token 一律失效，需重新登录一次 |
| 2026-11-19 | **归档用时间戳而非布尔列** | `archived_at` 非空即归档，顺带记下时间；取消归档写 NULL。SQL 必须用 CASE 区分三态（COALESCE 的 NULL 语义是「保持原值」，写不回 NULL）。时间用 `now() AT TIME ZONE 'UTC'`，与 `created_at` 的 naive UTC 对齐——裸 `now()` 在本机 `TimeZone=Asia/Shanghai` 下会偏 8 小时 |
| 2026-11-19 | **前端测试基线纠偏：以 exit code 为准** | 交接说「前端 195 passed」，实测 HEAD `12d8541` 上 `pnpm test` **exit 1**：`ConversationList.vue` 的 `v-for` 模板 ref 拿到数组，`.focus`/`.select` 抛 TypeError，vitest 记 6 个 Unhandled Rejection。修后 31 文件 / 209 条、exit 0。条数全绿不等于通过 |
| 2026-11-25 | **偏好学习照 Hermes 内置闭环，不做 UI** | 每 6 个用户回合后台复盘一次；模型输出整份 Markdown（只认有原话出处的显式长期纠正，禁止从话题/语气推断）；整份存 `preference_docs`，乐观锁 + 复盘游标同事务；每轮冻结注入 system。没有 API/UI/逐条 id，纠错只靠对话。旧逐字段偏好（`user_preferences`/learner）已下线，012 迁移删表 |
| 2026-11-25 | **简历优先：先评测与题目集，视频/沙箱押后** | 剩余时间有限，按「数字 → 异步产物 → CI」排序；anything2explainer 是 PolyForm Noncommercial、Remotion 自动化渲染另有商业许可，视频先走模板、不做代码生成；Windows 本地无真隔离，沙箱只放云端 |
| 2026-11-24 | **笔记本与会话合并成一层** | 用户的心智模型是「一个笔记本 = 一段对话」。保留 `notebooks` 表并吸收 `is_pinned/archived_at/last_message_at`，删除 `conversations`；messages / generation_runs 改挂 `notebook_id` 并补 CASCADE。对外仍是 `/api/notebooks/{id}` 单 id。代价：取消「一份资料开多个会话」（新会话 = 新空本，同内容重传只补关系不重解析）。旧库执行 `migrations/011` 前必须备份。2026-11-24 正式库已用 `CREATE DATABASE … TEMPLATE` 备份为 `final_speedrun_backup_20261124_1727`（确认无误后可删） |
| 2026-11-19 | **基线只记录不修复** | 首次真跑 6 轮：首 token 33.2–74.7s；答对 15% 却说「迟交扣分未提供」、说「补考记分未提供」而知识点里就有；取消 4→4、重生 4→4、重启逐字一致 |

---

---

## 附录 · 未完成的对抗性测试

2026-11-17 派出的「对抗性测试者」子代理（零上下文，给了 20 类敌意动作清单）在跑到一半时被叫停，**没有产出报告**。

它留下了 9 个脚本在 `frontend/e2e/review-adversarial-*`，编码了这些攻击面：

| 脚本 | 覆盖 |
|---|---|
| `00-setup` | 建测试账号与基础设施 |
| `01-api` | 鉴权、越权、路径与参数 fuzz |
| `01b-files` | 文件层：0 字节、损坏 docx、zip 改 .pdf、路径穿越文件名 |
| `02-input` | 输入层：超长、emoji/RTL/零宽、XSS、Markdown 与 LaTeX 注入 |
| `03-concurrency` | 并发：答到一半刷新、双击发送、双标签页、边删边聊 |
| `04-storage-ui` | localStorage 篡改、窄屏、缩放、断网 |
| `05-deepdive` | 深入复现 |

**重跑前必须知道的一条教训**：它中途报告「10 万字符标题打崩后端」与「两处越权/校验失效」，经核实全是误报——服务当时是被外部终止的（Windows 事件日志无崩溃记录），而它把 `status 0` 当成了成功响应。实测 10 万字符标题与 1/5/20MB 请求体都被 422 干净拦下。

**所以任何自动化断言之前，先查 `GET /api/health`；status 0 一律归为「环境不可用」，不得计入问题清单。**

真要重跑这套脚本，需要先起后端（含真实 LLM），且注意单次回答 30~60 秒。
