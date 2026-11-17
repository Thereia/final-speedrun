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
