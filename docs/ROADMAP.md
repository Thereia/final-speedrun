# 路线图与待办

> 这份文件是本项目的**唯一待办台账**。新会话接手前先读这里，不要凭记忆推断进度。
> 押后的事项必须写清「为什么押后」，否则半年后会有人重复决定一次。
>
> 最后更新：2026-11-17

---

## 一、已完成

| 能力 | 落点 | 证据 |
|---|---|---|
| 多路径学习 Agent（A 理解 / B 应试 / C 日常） | `backend/agent/graph.py` | 8 节点状态机，含工具失败回溯 |
| 文档上传 → 解析 → 分块 → 向量化 → pgvector 检索 | `backend/parsers/` | 真实链路 17/17 |
| JWT 双 token + Redis 黑名单 + 登录锁定 | `backend/auth/` | 38 条测试 |
| 限流 / trace_id / 全局异常 envelope | `backend/middleware/` | 35 条测试 |
| cache-aside（文档列表、偏好、会话归属） | `backend/cache/` + `services/` | 偏好一次对话仅 1 次查库 |
| SSE 流式对话 + 引用来源 + 工具并发 | `services/chat_service.py`、`agent/events.py` | 首帧 <0.01s；工具并发 1.7~2.6× |
| 对话消息持久化（去 checkpointer）+ 笔记本内检索 | `services/chat_service.py`、`migrations/002_drop_legacy_tables.py` | 进程重启实测 9/9；`tests/test_chat_history.py` 13 条 |
| 笔记本数据模型（notebooks / files / chunks / notebook_files / conversations / messages） | `storage/models.py`、`services/` | 真实环境验收：去重 / 引用计数 / 隔离全部通过，见 `docs/verification-notebooks.md` |
| PDF 解析端到端（上传 → 解析 → embedding → 笔记本内检索 → 引用来源） | `backend/parsers/pdf_parser.py` | `os-ch4-deadlock.pdf` 真实链路，见 `docs/verification-notebooks.md` §5 |
| 文档级联删除 | `services/document_service.py` | 真实环境 29/29 |
| 前端：登录、流式渲染、来源展示、登出、删文档 | `frontend/src/` | 61 条测试 |
| KaTeX 公式渲染 | `frontend/src/lib/markdown.ts` | `rawLatex: 0` |
| 问答客户端抽象（OpenAI 兼容 + 会话级请求头） | `backend/llm/chat.py` | 真实 socket 证明 |
| **服务端时间带时区** | `services/chat_service.py` 的 `_iso()` | 会话列表与历史消息不再差 8 小时 |
| **「本轮流程」持久化** | `messages.stages` + 迁移 003 | 历史会话也能看到流程，不再点一下就没 |
| **文件可停用而不删** | `notebook_files.is_enabled` + 迁移 004 | 默认全选、取消即排除；与 NotebookLM 一致 |
| **token 自动续期** | `frontend/src/api/index.ts` | 401 → refresh → 重放一次；并发去重、防死循环；流式打开后绝不重放 |
| 消息时间戳与「本轮流程」展示 | `frontend/src/components/ChatBox/MessageList.vue` | 当天只显示时分、跨天带日期；流程框展示实际经过的阶段与工具，默认折叠 |

完整验收记录见 `docs/verification-streaming.md`（流式对话）与 `docs/verification-notebooks.md`（笔记本数据模型 + 消息持久化）。

---

## 二、进行中

（当前无进行中的工作）

上一轮（2026-11-17）完成的数据模型改造已收尾：文档归属从「用户」改为「笔记本」，四个症状（#5 未勾选仍被使用 / #6 新对话文件还在 / #7 无历史会话 / #8 手动分类）一并解决。

设计与取舍见 `docs/adr-001-message-persistence.md`，验收证据见 `docs/verification-notebooks.md`。

---

## 三、押后（有明确理由，不是忘了）

### P0 · Agent 模块整体打磨（**用户决定：等其他部分都稳定后再单独做**）

2026-11-17 的陌生用户走查暴露：Agent 链路有一处会直接击穿用户信任的问题，但用户明确要求**先不碰 Agent，等前端与后端周边都稳定后再单独雕琢**。

以下四条属 Agent 模块，用户明确要求**等其他部分都稳定后再单独雕琢**。每条同样标注「现在/以后」——现在指本次专项之前能顺手做的，以后指这次专项要解决的。

**P0-1 · compose 看不到原文，导致「你明明有却说没有」**

现象：上传含「实验三占总评 15%、迟交每天扣 5 分」的文档后提问，回答正文写「现有工具输出未包含实验三的评分构成……当前材料未给出」，而同一屏的知识点里就摆着那段原文。

根因在流水线断点：

```
retrieve → 拿到原文（细节在）
  ↓
extract_kp → 提炼知识点（细节还在）
  ↓
select_tools → 只往下传「概念名」
  ↓
execute_tools → 按概念名重新生成内容 ← 原文细节在这里丢失
  ↓
compose → 只看到工具输出，看不到原文 → 断定「材料未给出」
```

- 现在：可以做一个临时缓解——compose 的 prompt 里附上检索命中的原文片段（不改流水线，只加输入）。能让回答不再说「材料未给出」，但原文仍要过一遍工具才到 compose
- 以后：**重构流水线**——工具生成的应是「加工结论」，原文片段应作为 compose 的一等输入，两者并列进入最后一步；或干脆让 compose 直接读检索结果、工具只做特定加工

**P0-2 · 引用来源是检索命中集合，不是 compose 实际读过的内容**

- 现在：**已完成**——UI 措辞改为「检索到的相关片段」，不再暗示这些被引用过
- 以后：与 P0-1 一起修。修好后来源才名副其实，也才能支撑内联引用编号

**P0-3 · 首字 23.6 / 34 / 41.8 秒，且正文成块刷出而非逐字**

- 现在：已做的缓解是第一跳就出阶段帧（首帧 <0.01s）+ 等待计时 + 可取消。**不解决首字慢**
- 以后：两条路。①「工具输出直出」——工具改成流式，谁先出字谁先给用户，compose 降级为可选串联，预期首字从 66s 降到 ~15s；②减少串行 LLM 调用次数（`extract_kp` 与 `select_tools` 合并）。两者都要动事件契约与前端

**P0-4 · 内联引用编号 `[1][2][3]`**
- 现在：保持现在这样——回答下方单独列出检索片段（第 9 条的「知识点可点击跳转」也依赖它）
- 以后：要求模型在生成时输出引用标记，后端解析校验（防模型瞎编号），前端渲染成可点击角标。**必须与 P0-1 一起做**，否则编号指向的内容 compose 根本没看过

记录这批发现时已知：用户视角报告全文见 `docs/review-fresh-user.md`。

---

### P1 · 内联引用编号 `[1][2][3]`

**目标**：回答正文里句尾标 `[n]`，点击跳到对应切片，像 NotebookLM。

**为什么押后**：内联编号要求**模型在生成时就输出引用标记**，后端才能把 `[n]` 定位到具体切片。现在 `compose_response` 的 prompt 没这个要求，模型不会输出；硬给句子编号就是编的，对不上原文。

**做的时候要动**：`agent/nodes.py` 的 compose prompt + 后端解析校验（防模型瞎编号）+ 前端渲染。

**建议与「工具输出直出」一起做**，两者都改 compose 这一跳。

---

### P1.5 · 断点续跑与时间旅行（引入 LangGraph checkpointer）

**目标**：图执行到中途暂停、等人审批后从暂停处继续（human-in-the-loop），或回放到任意历史状态重跑。

**为什么现在不做**：当前 8 个节点一口气跑完，**没有任何中断点**，所以 checkpointer 的核心能力用不上。为了「万一」提前引入，只会多一个依赖和一个 Windows 事件循环的坑（见 ADR-001）。

**触发条件很明确**：什么时候真需要它，什么时候再引入——

- 加「执行工具前让用户确认」
- 加「生成到一半让用户改方向」
- 加「失败自动重试且要从中断点恢复」

**做的时候**：`AsyncPostgresSaver` + `durability="exit"`（把每轮 8 个 checkpoint 降到 1 个）+ 定期 `prune()`。注意 Windows 上要显式设 Selector 事件循环。

---

### P1.6 · 长会话压缩

**目标**：会话超过上下文预算时，把早期消息总结成摘要塞在开头，再接最近几轮，避免「翻不到旧内容」也避免 prompt 过长。

**为什么现在不做**：这是独立功能（要额外 LLM 调用、要处理摘要质量与失效），不该混在数据模型改造里。先用 token 预算截断（存全部、喂最近约 6000 tokens）够用。

---

### P2 · PDF 原文视图 + 转换成学习材料

**目标**：左侧显示原 PDF 并高亮命中段落；能一键把内容转成笔记 / 思维导图 / 学习卡片（参考 NotebookLM）。

**为什么押后**：两个硬前置
- 原 PDF 高亮需要解析时保留**字符坐标**，现在完全没保留
- 「转换成另一种形式」需要独立的生成管线与多种模板

**已为它留的地基**：新模型里 `files` 保留原始文件路径与 sha256，将来能定位回原文。

---

### P3 · 「工具输出直出」压首字延迟

**背景**：SSE 已上线，但**首 token 仍在 42~78 秒**。实测确认这不是代码没流式，而是：
- `compose` 要把 3 个工具输出拼成上千字 prompt
- 该网关对长 prompt 的首字延迟本身就有 16~54 秒（12 字 prompt 仅 1.6s）

**方案**：工具本身改成流式，谁先出字谁先推给前端；`compose` 降级为可选（`COMPOSE_MODE=skip|merge`）。预期首 token 从 66s 降到 ~15s。

**为什么押后**：会推翻刚定好的事件契约（`token` 帧要加 `block` / `tool` 字段，新增 `block_done` 事件），前端需同步改约 60 行。属 Agent 改造，需要连续投入。

---

### P4 · 偏好设置面板

**现状**：后端 `GET/PATCH /api/preferences/{user_id}` 完整可用（4 个字段），前端**零 UI**。用户被学到的偏好既看不见也改不了。

**顺带要修的既有缺陷**：`learner.learn()` 的 LLM 提取分支要求 `recent_history` 长度 ≥ 3，但 `services/chat_service.py` **从来没传这个参数**——所以 LLM 意图提取是死代码，只有关键词规则匹配在工作。

**为什么押后**：优先级低于模型改造，模型定稿后再做可避免改两次。

---

## 四、待修清单

每一项都写两段：**现在** = 不改架构就能做的浅修；**以后** = 该做的深修（多半落在 Agent 模块或一次专项重构）。

分两批是因为用户要求「分开逐渐做」：先修影响信任的硬 bug，再修体验。

### 已完成（批次一 + 批次二部分条目）

2026-11-18 完成，每条均已提交并跑过全量：

| 条目 | 落点 |
|---|---|
| 服务端时间差 8 小时 | `_iso()` 补 UTC 标记；naive 值按 UTC 解释 |
| 历史会话看不到「本轮流程」 | 加 `messages.stages` + 迁移 003；流式循环收集阶段文案随消息落库 |
| 文件只能删不能停用 | 加 `notebook_files.is_enabled` + 迁移 004；检索加 `AND nf.is_enabled`；PATCH 接口与前端勾选框 |
| 登录 15 分钟必被踢 | `refreshAccessToken()` 单例 Promise 并发去重；axios 与 fetch 流两条链路各自处理 |
| 流程框位置 | 移到气泡上方 |
| 注册报错泄漏框架前缀 | `stripFrameworkPrefix()` 剥 `Value error,` / `Assertion failed,` |
| 公式复制重复三遍 | KaTeX 改 `output: 'html'` |
| 「参考来源」措辞不诚实 | 改为「检索到的相关片段」 |

### 剩余 · 体验与文案

**6 · 流程内容名不副实**（小 → 大）
- 现在：只有阶段名，「本轮流程」这个叫法比「思考过程」诚实，但仍然只是节点名。浅修 = 让事件帧带**真实数据**：检索到几段/最高相似度、提取几个知识点、选了哪些工具、每个工具耗时
- 以后：**Agent 模块**——换成支持 reasoning 的模型，流式输出推理内容；那时才配叫「思考过程」

**7 · pptx 拒绝文案**（小）
- 现在：**不算缺陷**。只改文案：提示「请先另存为 PDF 再上传」
- 以后：真正值得做的是**扫描件 / 图片型 PDF 的 OCR**——学生拍课件远比 pptx 常见

**8 · 空笔记本回答未标注来源性质**（小）

> 对照参考产品：[官方帮助页](https://support.google.com/notebooklm/answer/16179559) 明确写着
> 「Chat responses in Gemini Notebook **only use data from your sources**……you may get
> "Gemini Notebook can't answer this question"」。也就是 **NotebookLM 会拒答**，而我们用
> 通用知识兜底。这是产品定位差异不是 bug：拒答不编造但显得死板，兜底不碰壁但用户分
> 不清答案来自材料还是模型。至少要把「本次回答未使用任何文件」标出来。
- 现在：明确提示「本次回答未使用任何文件」；顺带修掉「问什么都夹公式+适用场景」的 `output_format` 模板强迫
- 以后：无来源时显式切换成「通用问答模式」，与「基于材料的问答」在 UI 上区分

**9 · 知识点灰块无标签**（小）
- 现在：加标签或分组标题
- 以后：知识点可点击跳到来源片段——与内联引用同源，一起做

**11 · 新建笔记本后不自动进入**（小）
- 现在：创建成功即跳转进工作区
- 以后：无需再改

**13 · 首页只有一个笔记本时过于空旷**（小 → 中）
- 现在：加空态引导 + 把「新建」做成等尺寸占位卡
- 以后：若仍不满意，改成**侧边栏导航**（取消卡片首页）。代价是丢掉卡片隐喻。**这是一次专项重构**

### 撤销的条目

**原「.pptx 不支持 · 需加解析器」撤销**——用户指出参考产品同样不支持，技术上也确实不划算。降级为第 7 条的文案问题，并把「真正值得做的是 OCR」记在那里。

### 未排期

**14 · 真实多 worker 并发验证**（小 → 中）
- 现在：跑一次 `--workers 4` 确认没有进程内共享状态的隐患（`get_chat_client()` 是进程内单例、限流与缓存走 Redis 应该没问题）
- 以后：若要在多 worker 下做客户端级限流或复用连接，考虑挪到 Redis 或每 worker 独立

**15 · Docker 构建验证**（中）
- 现在：本机没有 Docker，至少把 Dockerfile 在 CI 或远端跑一次真 build
- 以后：加 CI（build + pytest + pnpm test + build 产物校验）

**16 · 测试基建收敛**（中）
- 现在：测试代码 6116 行已超生产代码 4928 行；`graphify god-nodes` 前 12 名里 8 个是测试辅助函数（`make_db`/`db`/`cleanup_user`/`headers_for`/`FakeRedis`/`make_client`/`unique_user`/`InMemoryChatRepository`），图谱已看不出业务核心
- 以后：抽公共夹具、按 unit / integration / e2e 打标记分层，让「默认跑的快」和「要真库的慢」可以分开执行

---

## 五、已知债务（不打算现在修，但必须知道）

**1. `tests/test_integration.py` 的提交边界是坏的**

这个文件被三个并行成员同时修改，最终快照整体进了提交 `44645b5`。后果：在中间提交 `15e4a6b` 上单独跑 `pytest tests/test_integration.py` 会得到 `2 failed`——`api/chat.py` 要 `astream`，而假图 `_FakeGraph` 只有 `ainvoke`。

影响 `git bisect` 与单提交 `git revert`，不影响 HEAD 正确性。已 push，不重写历史。

**2. 会话归属校验曾靠 Redis 缓存（已随 T3 消除）**

旧实现把 `session:{id}:uid` 存在 Redis，Redis 挂掉时 fail-open 放行——这是安全判断而非纯性能，理论上可被利用。T3 之后会话归属完全由 `conversations → notebooks(user_id)` 的外键链在库里判定，Redis 不再是归属判据，这一条债务随之消失。

**3. `notebooks.user_id` / `files.user_id` 是 `String(255)` 用户名，`users.id` 是 UUID**

两者仍无外键，靠 username 字符串关联。改造时保留了这一口径（JWT 里就是 username，避免每请求多查一次库），归属安全性由 `notebooks.user_id` 的显式校验保证。若要改成 UUID 外键，需要一次涉及全部查询的迁移。

---

## 六、决策记录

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
