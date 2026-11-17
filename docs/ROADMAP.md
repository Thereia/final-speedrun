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

完整验收记录见 `docs/verification-streaming.md`（流式对话）与 `docs/verification-notebooks.md`（笔记本数据模型 + 消息持久化）。

---

## 二、进行中

### 数据模型改造：文档归属从「用户」改为「笔记本」

**起因**：以下四个问题在 2026-11-17 被确认为同一病根，分开修会返工。

| 编号 | 症状 | 现行为 | 根因 |
|---|---|---|---|
| #5 | 上传了文件但没勾选，AI 仍据其作答 | 未勾选 = 不传 `document_ids` = 全量检索 | 无勾选即无限制 |
| #6 | 新开对话，文件列表仍在 | 文档挂 `user_id`，不挂对话 | 文档不随对话隔离 |
| #7 | 没有历史会话列表 | 会话只是无主题 UUID，无查询接口 | 会话无归属容器 |
| #8 | 要用户手动选课件/作业/试卷 | 上传时必选 category，且检索按其过滤 | 文档脱离上下文后只能靠标签找回 |

**目标模型**

```
users
 └── notebooks (id, user_id, title, created_at, updated_at)
      ├── notebook_files ──> files (user_id, sha256, 原文件, 解析结果)
      │                        └──< chunks (content, embedding, chunk_index)
      └── conversations (id, notebook_id, title, created_at, last_message_at)
               └──< messages (id, conversation_id, role, content, sources JSONB, created_at)
```

完整 DDL 与 API 契约见 `docs/adr-001-message-persistence.md`。

**消息持久化：自建 `messages` 表，不用 LangGraph checkpointer**（详见 ADR-001）

理由按权重排序：

1. **代码改动量更小**：用 checkpointer 要把 `graph` 从模块级单例改成启动时构建并注入 saver；不用它只是删掉 `MemorySaver`，`graph` 保持单例，只在 `chat_service` 里加一段「从表读历史」
2. **避开只在特定启动方式下才炸的坑**：`psycopg` 在 Windows 默认事件循环（Proactor）下抛 `InterfaceError`，而 uvicorn 的 `use_subprocess = reload or workers>1`，所以带 `--reload` 正常、不带就崩。这种「有时行有时不行」的问题最容易在演示当天出事
3. 存储增长方式不同（checkpointer 每轮存完整消息列表，近似平方；自建表单条追加）。**这条是可以缓解的**——LangGraph 有 `durability="exit"` 与 `prune()`，所以它不是「不可用」，只是不该被当成聊天记录存储

**已澄清的误解**：checkpointer 提供的是「图执行过程的可恢复性」（断点续跑、时间旅行、全状态快照），我们需要的只是「对话内容的可查询性」。两者不是同一件事。

**上下文窗口：存全部，喂最近一段**

- 存储：所有消息进表，一条不截断，用户随时可翻
- 喂模型：按 token 预算取最近约 6000 tokens，且至少保留最近 4 条（2 轮）
- 为什么不是越多越好：本网关首字延迟随 prompt 长度陡增（实测 12 字 1.6s、760 字 18s、1027 字出现过 54s），上下文大小直接影响用户等待
- 参数放配置，不做死值

**内容寻址去重**：上传时算 sha256，`UNIQUE(user_id, sha256)` 命中的话不落盘、不解析、不 embedding，只插一条 `notebook_files` 关系。同一份 PDF 在第二个笔记本里上传应当秒开。

**已定决策**

| 决策 | 结论 | 理由 |
|---|---|---|
| 消息存储 | 自建 `messages` 表，移除 checkpointer | 见上 |
| 去重范围 | 按用户（`UNIQUE(user_id, sha256)`） | 全局复用会让 B 检索到 A 的文件路径与内容，属数据泄漏 |
| 删除语义 | 引用计数：笔记本内删除只删关系；所有笔记本引用归零才真删文件与 chunks | 项目无定时任务基础设施，惰性清理要额外搭 cron |
| 同名文件 | `notebook_files.display_name` 存各自上传时的名字，空则回落到 `files.original_filename` | 用户看到自己上传时的名字 |
| 消息分支（parent_id） | **不做** | 展示与追问用顺序列表就够；将来真要，`ALTER TABLE` 一行即可 |

**检索 SQL 变化**

```sql
-- 现在
WHERE dc.user_id = $2 AND dc.document_id = ANY(CAST($3 AS uuid[]))
-- 之后
WHERE dc.file_id IN (SELECT file_id FROM notebook_files WHERE notebook_id = $1)
```

**chat 接口变化**：`POST /api/notebooks/{notebook_id}/chat/stream`，请求体不再有 `document_ids`。

**会作废的东西**：前端勾选机制、`category` 概念与相关缓存失效逻辑、`documents` 表。

**进度（2026-11-17）**

- **T1 已完成**：六张新表（notebooks / files / chunks / notebook_files / conversations / messages）已随 `init_db()` 建好且幂等；`migrations/001_notebooks.py` 可重复执行（为有旧文档的用户建「默认笔记本」，chunks 原样复制 embedding，不调 embedding API）；笔记本 CRUD 与文件上传/删除接口上线，上传按 `UNIQUE(user_id, sha256)` 内容寻址去重，删除按 `notebook_files` 引用计数。旧 `documents` 链路未动（双轨期）。
  验证：`pytest tests/ -q` 174 passed；`tests/smoke_notebooks.py` 在 8600 端口真实 PG+Redis+embedding 下 33/33。
- **T3 已完成**（2026-11-17）：对话改造。图不再挂 checkpointer（`agent/graph.py` 的 `compile()` 无参），上下文每轮从 `messages` 表重建后整段喂进 `state["messages"]`；`conversations` 首次提问自动建行、标题取首条用户消息前 20 字；一轮写两行 `messages`（assistant 行带 `sources` JSONB）并推进 `last_message_at`；`done` 帧字段 `session_id` → `conversation_id`；检索改为 `chunks JOIN notebook_files WHERE notebook_id = ?`（`FileIngestionService.search`），不再有 `document_ids`；新增 `GET /notebooks/{id}/conversations`、`GET /notebooks/{id}/conversations/{cid}/messages` 两个历史读取接口；删除 `api/documents.py`、`services/document_service.py`、`Document/DocumentChunk/Session/ConversationCheckpoint` 模型与 `documents/document_chunks/sessions/conversation_checkpoints` 四张表（`migrations/002_drop_legacy_tables.py`，幂等；001 在旧表不存在时自动跳过）。
  验证：`pytest tests/ -q` 174 passed（真实 PG 用例不 skip）；`tests/smoke_chat_restart.py` 在 8700 端口真实 PG+Redis+LLM 下两进程重启 9/9（杀进程后第二轮仍答出第一轮给的 7391）。
- **T5 已完成**（2026-11-17）：真实 PG + Redis + LLM + Chromium 全链路验收。同一 PDF 上传两个笔记本第二次 `deduped=true`（PG 只有 1 行 `files`、`chunks` 未翻倍，两个笔记本都能检索）；删文件 / 删笔记本两条引用计数路径都是「引用归零才删库与落盘文件」；NB1（仅 docx）提问不命中 NB2（仅 PDF）的文件；**停掉后端重启 + 重新登录后历史会话与消息仍可读**，且重启后的 prompt 里确实带着上一轮 assistant 回答（自编暗号 742916 复述 + LLM 调用日志三段 messages）；回归 172 passed / 前端 105 passed。
  验证：`docs/verification-notebooks.md`（含 SQL 证据、事件帧、截图 `docs/shots/35~43-t11-*.png`、原始数据 `docs/verification-data/t11-*`）。
  遗留（不阻塞）：`category` 概念功能层已删净，但 `cache/keys.py` 的 `DOCS_LIST_KEY`、`tests/e2e_full_chain.py`、`agent/events.py:43` 注释仍引用旧概念，待清理。

---

## 三、押后（有明确理由，不是忘了）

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
| #1 消息时间戳 | `chat.ts` 每轮已生成 `timestamp`，`MessageList.vue` 从未渲染 | 小 |
| #2 本轮流程展示 | 后端已在 `done` 事件返回 `selected_tools`、流中推送 8 个 `stage` 帧，前端一次没读过 | 小 |
| 真实多 worker 并发验证 | 目前单进程 uvicorn，`get_chat_client()` 是进程内单例 | 小 |
| Docker 构建验证 | 本机无 Docker，Dockerfile 从未真正 build 过 | 中 |

---

## 五、已知债务（不打算现在修，但必须知道）

**1. `tests/test_integration.py` 的提交边界是坏的**

这个文件被三个并行成员同时修改，最终快照整体进了提交 `44645b5`。后果：在中间提交 `15e4a6b` 上单独跑 `pytest tests/test_integration.py` 会得到 `2 failed`——`api/chat.py` 要 `astream`，而假图 `_FakeGraph` 只有 `ainvoke`。

影响 `git bisect` 与单提交 `git revert`，不影响 HEAD 正确性。已 push，不重写历史。

**2. 会话归属校验曾靠 Redis 缓存（已随 T3 消除）**

旧实现把 `session:{id}:uid` 存在 Redis，Redis 挂掉时 fail-open 放行——这是安全判断而非纯性能，理论上可被利用。T3 之后会话归属完全由 `conversations → notebooks(user_id)` 的外键链在库里判定，Redis 不再是归属判据，这一条债务随之消失。

**3. `Document.user_id` 是 `String(255)` 用户名，`User.id` 是 UUID**

两者没有外键关系，靠 username 字符串关联。新模型改造时一并理顺。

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
