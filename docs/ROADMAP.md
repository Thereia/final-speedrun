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

修法方向：compose 的输入里要带上检索命中的关键原文（或让工具透传原文片段），而不是只给工具生成结果。

**P0-2 · 引用来源是检索命中集合，不是 compose 实际读过的内容**

界面上「参考来源」列的是 retrieve 的结果，但 compose 从未见过这些内容，于是出现「来源里有、回答说没有」。与 P0-1 同源，一起修。

**P0-3 · 首字 23.6 / 34 / 41.8 秒，且正文成块刷出而非逐字**

已在 `docs/verification-streaming.md` 量化过：瓶颈是 compose 阶段 prompt 上千字，而本网关对长 prompt 的首字延迟本身就有 16~54 秒。另有观察：正文常在末尾一次性刷出 3~4 块，逐字感弱（上游分片粒度大）。

**P0-4 · 内联引用编号 `[1][2][3]`** —— 见下方 P1，与 P0-1 一起做更合理。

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

## 四、待办（未排期）

| 事项 | 说明 | 量级 |
|---|---|---|
| 真实多 worker 并发验证 | 目前单进程 uvicorn，`get_chat_client()` 是进程内单例 | 小 |
| Docker 构建验证 | 本机无 Docker，Dockerfile 从未真正 build 过 | 中 |
| **服务端时间差 8 小时** | `created_at` 用 `datetime.utcnow()`（naive UTC），序列化成 `2026-11-17T14:33:00` 无 `Z`；前端 `new Date()` 按本地解析 → 会话列表与历史消息显示 14:33 而实际 22:33。前端自己生成的消息时间正确。修法：序列化时补 UTC 时区标记 | 小 |
| **登录 15 分钟必被踢** | `refresh_token` 存在 localStorage 但前端**从未调用** `/api/auth/refresh`；access_token 15 分钟过期后 401 直接弹回登录页。修法：401 → 尝试 refresh → 重试原请求，失败再登出 | 小 |
| 知识点灰块无标签 | `msg__chips` 只渲染内容不标「知识点」，陌生用户会把它当成参考来源的延续（实测误判）。加一个标签或分组标题 | 小 |
| .pptx 不支持 | 上传直接 422「只支持 PDF 和 DOCX」。学生课件大头是 PPT，输入侧就把人挡住。需加 pptx 解析器（python-pptx） | 中 |
| 注册报错泄漏框架前缀 | UI 直接显示 `Value error, password 至少 8 位`，应去掉 Pydantic 的 `Value error, ` 前缀 | 小 |
| 新建笔记本后不自动进入 | 建完还停在列表，需再点一次卡片 | 小 |
| 空笔记本提问不拒答 | 没有任何来源时仍用通用知识作答，还会夹一个与文档无关的公式。应在无来源时明确提示「本笔记本还没有文件」 | 小 |
| 公式复制出来是重复三遍乱码 | KaTeX 同时渲染 HTML 与 MathML，选中复制会拿到重复内容。可用 `output: 'html'` 或复制时清理 | 小 |
| 测试基建收敛 | 测试代码 6116 行已超生产代码 4928 行；`graphify god-nodes` 前 12 名里 8 个是测试辅助函数（`make_db`/`db`/`cleanup_user`/`headers_for`/`FakeRedis`/`make_client`/`unique_user`/`InMemoryChatRepository`），图谱已看不出业务核心。可考虑把重复夹具抽成 conftest/conftest 等价物 | 中 |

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
