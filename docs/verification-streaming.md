# SSE 流式对话全链路验收报告

> 验收人：verifier（AgentTeams 任务 t6）  
> 验收时间：2026-11-17 12:50–13:07（Asia/Shanghai）  
> 被测对象：工作区改动（基于 `ee3b083`，24 个修改文件 + 19 个新增代码/测试文件，含 t1–t5 交付；本次验收另加报告与 `frontend/e2e/t6-check.mjs`）  
> 环境：真实 PostgreSQL 18.7 + pgvector（`192.168.153.129:5432`）、真实 Redis（`192.168.153.129:7000`）、真实 LLM 网关（`opencode.ai/zen/go/v1`，`deepseek-v4.1-flash`）、真实浏览器 Chromium（Playwright）  
> 本文所有结论都可在 `docs/verification-data/` 与 `docs/shots/` 里找到原始数据/截图

---

## 0. 一句话结论

**流式链路在真实环境成立**：首帧（stage）API 侧 4 次采样 4–7 ms，浏览器侧 0.13 s（受 120 ms 轮询粒度限制），阶段帧逐条推进，token 逐字渲染（89–163 个增量帧），参考来源可见，追问复用同一会话，文档级联删除与登出符合预期；回归 154（后端）+ 61（前端）全绿。

**但要纠正一个容易混淆的预期**：流式改善的是「等待期间一直有反馈」和「答案逐字出现」，**不是「首字变快」**。本次 6 次采样，首 token 延迟 42.6–78.4 s（中位数 60.2 s），与本网关对长 prompt 的首字延迟特性一致——compose 阶段要把 3 个工具输出拼进 prompt（实测 949–1143 字符），首字必然落在几十秒量级且波动极大。

---

## 1. 验收结论总览

| # | 验收项 | 结果 | 关键证据 |
|---|---|---|---|
| 1 | 真实链路：注册 → 登录 → 上传 docx → 勾选 → 提问 | ✅ 通过 | `201/200/200`，上传返回 3 切片（§3.1） |
| 2 | stage 帧逐条出现 | ✅ 通过 | 6 个阶段帧按 0.007→0.285→0.292→7.021→11.597→41.261 s 依次到达（§3.2） |
| 3 | token 逐字出现 | ✅ 通过 | 92 个 token 帧，间隔中位数 37 ms；浏览器侧 41 个增量采样，8→833 字逐步增长（§3.3、§4） |
| 4 | 参考来源可见 | ✅ 通过 | `sources` 帧 3 条（`os-ch3-scheduling` 第 1/2/3 片，相似度 73.7%/67.7%/59.6%）；UI 折叠区渲染 + 展开原文（截图 29） |
| 5 | 追问续接同一会话 | ⚠️ 部分通过 | session_id 复用、上一轮**用户问题**进入上下文；但上一轮**助手回答**没有进入 prompt（§8，属既有缺陷，非本次改动引入） |
| 6 | 首帧（stage）延迟 < 1 s | ✅ 通过 | API 侧 4 次 0.004–0.007 s；浏览器侧 0.13 s（120 ms 轮询粒度）（§5） |
| 7 | 首 token 至少 3 次采样 + min/中位/max | ✅ 通过 | 6 次采样：min 42.607 s / 中位 60.19 s / max 78.36 s（§6） |
| 8 | 工具并发生效 | ✅ 通过（绝对耗时与「13 s」预期不符，见 §7/§13） | 每次 execute_tools 墙钟 = 最慢单个工具；串行合计 34.6–50.2 s vs 实测 14.4–29.7 s，加速 1.7–2.6× |
| 9 | 删除文档：列表消失 + 检索不命中 | ✅ 通过 | 列表 1→0、检索 3 命中→0、切片 3→0、落盘文件删除、二次删除 404（§9） |
| 10 | 登出回登录页 | ✅ 通过 | 顶栏「退出」→ 登录页，token/session 清空，刷新仍在登录页（§10，截图 34） |
| 11 | 回归：后端 pytest / 前端 vitest | ✅ 通过 | `154 passed in 5.68s` / `11 files, 61 tests passed`（§12） |
| 12 | JSON 端点未因服务化退化（补充项） | ✅ 通过 | `POST /api/chat/` 200，46.75 s，`sources` 3 条（additive 字段）（§11） |

---

## 2. 环境与启动方式（含两处需要说明的适配）

### 2.1 启动命令

```bash
# 后端：127.0.0.1:8400（真实 PG + Redis + LLM，.env 未改动）
cd backend
.venv/Scripts/python.exe /e/tmp/t6_server.py      # 内部 uvicorn main:app --host 127.0.0.1 --port 8400

# 前端：localhost:5180（vite dev）
cd frontend
pnpm exec vite --port 5180 --strictPort

# 浏览器验收（真实后端，非 mock）
node e2e/t6-check.mjs
```

健康检查：`GET http://127.0.0.1:8400/api/health` → `{"status":"healthy"}`；启动日志显示 `database_initialized`、`redis_initialized`，说明确实连上了真实 PG/Redis。

### 2.2 两处适配（都不改仓库业务代码）

1. **后端用了一个计时包装器启动**（`E:/tmp/t6_server.py`，仓库外）。它只在进程内给 `ChatClient.text/json/stream` 套一层日志，记录每次 LLM 调用的开始/结束时间、prompt 字符数、消息角色与长度、首块耗时、分块数，产出 `docs/verification-data/t6_llm_calls.jsonl`。业务行为完全不变（原方法原样调用，流式仍返回同步生成器）。§6 的 prompt 大小、§7 的工具并发、§8 的上下文构成都来自这份日志。
2. **本机 8000 端口做了 TCP 转发到 8400**（`E:/tmp/vfwd8000.py`，几十行 asyncio）。原因：`frontend/vite.config.ts` 里 `/api` 代理目标写死 `http://localhost:8000`，而验收要求后端跑 8400。为避免改仓库配置，用本地转发把两者接上。

> 附带发现（不影响验收）：`pnpm run dev -- --port 5180` 在 pnpm 11 下会把 `--` 原样传给 vite（`$ vite "--" "--port" "5180"`），实际起在默认 5173；本轮改用 `pnpm exec vite --port 5180 --strictPort`。

---

## 3. 真实链路：API 侧（真实 PG/Redis/LLM）

原始数据：`docs/verification-data/api_verify.json`（12:53–12:56 一轮完整流程）。

### 3.1 注册 / 登录 / 上传 / 列表

```
[12:53:14] register: 201
[12:53:14] login: 200
[12:53:15] upload: 200 {"document_id":"229e7de8-8d59-4475-b5d8-586e1b57f04f","title":"os-ch3-scheduling","chunks":3}
[12:53:15] list: 200 total=1 titles=['os-ch3-scheduling']
```

测试素材：`backend/tests/fixtures/os-ch3-scheduling.docx`（37 KB，解析成 3 个切片并写入真实 pgvector）。

### 3.2 阶段帧逐条到达（选中文档、路径 C）

请求体（`document_ids` 只含刚上传的文档）：

```json
{"session_id":"","message":"第 3 章进程调度讲了哪些调度算法？请对比 FCFS、SJF 和时间片轮转。",
 "learning_path":"C","document_ids":["229e7de8-8d59-4475-b5d8-586e1b57f04f"]}
```

事件流时间线（相对请求发出时刻）：

| 相对时间 | 帧 | 内容 |
|---|---|---|
| 0.007 s | stage | `load_context` / 加载偏好 |
| 0.285 s | stage | `retrieve` / 检索文档 |
| 0.291 s | sources | 3 条，全部来自 `os-ch3-scheduling`（第 1/2/3 片） |
| 0.292 s | stage | `extract_kp` / 提取知识点 |
| 7.021 s | stage | `select_tools` / 选择工具 |
| 11.597 s | stage | `execute_tools` / 执行工具 |
| 41.261 s | stage | `compose` / 组织回答 |
| 54.892 s | token ×92 | 首个增量文本，此后 37 ms/帧（中位）连续到达 |
| 58.252 s | done | `session_id`、5 个知识点、3 个已选工具 |

原始帧样例（完整原文见附录 A）：

```text
data: {"type":"stage","stage":"load_context","label":"加载偏好"}
data: {"type":"stage","stage":"retrieve","label":"检索文档"}
data: {"type":"sources","sources":[{"doc_title":"os-ch3-scheduling","chunk_index":0,"score":0.7372,"content":"操作系统 第 3 章 进程调度…"}]}
data: {"type":"stage","stage":"extract_kp","label":"提取知识点"}
…
data: {"type":"token","text":"背景引入："}
data: {"type":"done","session_id":"11c52913-…","knowledge_points":["…"],"selected_tools":["knowledge_explainer","quiz_generator","analogy_generator"]}
```

路径 A（不选文档）的链路同样逐条到达，且多一个 `analyze_a` 阶段：`0.004 load_context → 0.229 retrieve → 0.233 extract_kp → 12.532 analyze_a → 26.927 select_tools → 33.797 execute_tools → 59.825 compose`，来源帧为 `sources: []`（该用户已无文档），符合「检索范围=实际可检索范围」的语义。

### 3.3 token 是否真的逐字

`api_verify.json` 里 sample1：92 个 token 帧，正文合计 509 字，**帧间隔中位数 37 ms、最大 66 ms**；同一个流里首个 token 与 `compose` 阶段帧相差 13.6 s（即 LLM 首块延迟），之后一次性连发——这正是「首字慢、后续快」的预期形态，与「等待期间有反馈」的验收口径一致。

---

## 4. 真实链路：浏览器侧（Playwright + 真实后端）

脚本：`frontend/e2e/t6-check.mjs`（在仓库内，可重跑），结果：`docs/verification-data/ui_verify.json`。

流程与结果：

| 步骤 | 结果 |
|---|---|
| 打开 `http://localhost:5180` | 登录页正常（`Final Speedrun · 多路径智能学习助手`） |
| 注册 `uivf891562493` | 201 → 自动进首页，token 已落 localStorage |
| 上传 docx | 提示 `已上传：os-ch3-scheduling`，列表出现 1 篇 / `3 切片` |
| 勾选文档 | 选中 1 篇 |
| 提问 1 | 阶段 0.13 s 出现；56.69 s 首 token；61.83 s 收尾，正文 833 字 |
| 参考来源 | 折叠区 `参考来源（3）`，展开后标题 `os-ch3-scheduling`、`第 1 片 · 相似度 73.7%`、摘要 + 展开原文 |
| 追问 | 78.36 s 首 token；83.74 s 收尾，正文 965 字；消息数 4；会话 id 前后一致 |
| 删除文档 | 确认框 → 列表 1→0，`0 篇` + 空状态 |
| 登出 | 回登录页，token/session 均 null，刷新后仍在登录页 |

浏览器侧阶段时间线（点击发送后轮询 120 ms 一次，读 `data-stage`）：

| 时间 | 阶段 | 界面文案 | 累计字数 |
|---|---|---|---|
| 0.13 s | `load_context` | 正在加载偏好… 已等待 0 秒（可取消） | 0 |
| 0.33 s | `extract_kp` | 正在提取知识点… | 0 |
| 7.44 s | `select_tools` | 正在选择工具… | 0 |
| 13.14 s | `execute_tools` | 正在执行工具… | 0 |
| 36.21 s | `compose` | 正在组织回答…（已等待 56 秒） | 0 → 8 → 45 → 65 → … |
| 61.83 s | — | 等待区消失 | 833 |

截图（`docs/shots/`）：

- `24-t6-register.png` 注册页
- `25-t6-uploaded.png` 上传成功 + 文档选中
- `26-t6-stage-waiting.png` 首帧后：空回答气泡 + 光标 + 「正在加载偏好… 已等待 0 秒（可取消）」
- `27-t6-token-streaming.png` 56 s：正文已出一段（`背景：进程调度决定就`），来源折叠区已就位
- `28-t6-answer.png` 完整回答（表格/公式渲染正常）
- `29-t6-sources.png` 来源展开：标题 + 第 N 片 + 相似度 + 摘要 + 展开原文
- `30-t6-followup-stage.png` / `31-t6-followup-token.png` / `32-t6-followup-answer.png` 追问
- `33-t6-after-delete.png` 删除后 `0 篇` + 空状态
- `34-t6-logout.png` 登出回登录页

> 说明：脚本里 `.source__title` 的 `innerText` 在 `details` 折叠时读到空串（浏览器不为折叠内容排版），所以 `ui_verify.json` 里 `sourcesUI.titles` 是三个空串；展开后的截图 29 与 `summary`（`参考来源（3）`）证明渲染正确。这是脚本读取顺序问题，不是产品问题。

---

## 5. 首帧延迟（硬标准 < 1 s）

| 场景 | 采样时刻 | 首帧 | 首帧类型 |
|---|---|---|---|
| API 选中文档 | 12:53:15 | **0.007 s** | stage `load_context` |
| API 同会话追问 | 12:54:13 | **0.005 s** | stage `load_context` |
| API 不选文档（路径 A） | 12:55:22 | **0.004 s** | stage `load_context` |
| 原始帧抓取 | 13:05:12 | **0.004 s** | stage `load_context` |
| 浏览器（120 ms 轮询粒度） | 12:59:5x | **0.13 s** | stage `load_context` |
| 浏览器（追问） | 13:00:5x | **0.13 s** | stage `load_context` |

服务端 uvicorn 访问日志也印证：`POST /api/chat/stream … status_code: 200, latency_ms: 2`（这里的 latency 是「返回 StreamingResponse 对象」的耗时，不含后续生成）。

结论：**首帧 < 1 s 稳定达成，实测比阈值小两个数量级**。

---

## 6. 首 token 延迟采样（6 次，2026-11-17 12:53–13:05）

| # | 场景 | 采样时刻 | compose prompt 字符数 | 首 token 延迟 | 本次总耗时 |
|---|---|---|---|---|---|
| 1 | API 选中文档（路径 C） | 12:53:15 | 1023 | 54.892 s | 58.252 s |
| 2 | API 同会话追问 | 12:54:13 | 1017 | 63.691 s | 69.290 s |
| 3 | API 不选文档（路径 A） | 12:55:22 | 1143 | 65.039 s | 67.202 s |
| 4 | 浏览器（路径 C） | 12:59:59 | 1064 | 56.690 s | 61.830 s |
| 5 | 浏览器追问 | 13:00:57 | 1040 | 78.360 s | 83.740 s |
| 6 | API 原始帧抓取（路径 C，无文档） | 13:05:12 | 949 | 42.607 s | 45.488 s |

**min 42.607 s / 中位 60.19 s / max 78.360 s**（prompt 949–1143 字符）。

解读：

- 首 token = 「前 6 个阶段耗时」+「LLM 首块延迟」。本网关对千字级 prompt 的首块延迟实测 5.2–46.1 s（`t6_llm_calls.jsonl` 的 `first_chunk_s`，同为 949–1143 字符的 prompt 却差近 9 倍），所以首 token 数值波动大是**网关特性**，不是流式没生效。
- 流式带来的确定改善是：这段几十秒里，界面从 0.13 s 起就在推进阶段文案（§4 时间线），而不是像改造前那样 51.6 s 一片空白。
- 因此本报告不把「首 token 延迟」当阈值，只作为采样记录。

---

## 7. 工具并发生效（事件流时间戳 + LLM 调用区间）

「execute_tools 阶段墙钟」= 事件流里 `compose` 帧时间 − `execute_tools` 帧时间；「单工具耗时」= LLM 调用日志里同一会话 3 个 `text` 调用的持续时间；「串行合计」= 三者相加。

| 运行 | 3 个工具各自耗时 | 串行合计（若串行） | execute_tools 实测 | 加速比 |
|---|---|---|---|---|
| API 12:53:15 | 8.903 / 11.544 / 29.662 s | 50.109 s | 29.664 s | 1.69× |
| API 12:54:13 | 11.190 / 15.069 / 23.900 s | 50.159 s | 23.902 s | 2.10× |
| API 12:55:22 | 8.728 / 9.399 / 26.024 s | 44.151 s | 26.028 s | 1.70× |
| 浏览器 12:59:36 | 12.384 / 14.344 / 23.052 s | 49.780 s | 23.07 s（13.14→36.21） | 2.16× |
| 浏览器 13:00:41 | 12.455 / 12.462 / 15.923 s | 40.840 s | 15.92 s（16.28→32.20） | 2.57× |
| 原始帧 13:04:58 | 9.974 / 10.220 / 14.356 s | 34.550 s | 14.36 s（12.266→26.624） | 2.41× |

关键判据：**每次 execute_tools 墙钟都等于「最慢的那个工具」**（差值 ≤ 0.05 s），并且 3 个工具的 LLM 调用在同一秒内同时开始（日志里 `started_at` 相差 ≤ 2 ms），区间互相重叠。串行执行不可能出现这种形状。

需要如实说明的是：**本次没有出现「13 秒左右」的绝对值**。队长基线的 13 s 来自「每个工具约 6 s」的一次采样；本轮单工具本身就要 8.7–29.7 s（网关波动），所以阶段墙钟落到 14.4–29.7 s。并发优化本身成立，但把 13 s 当验收阈值不成立（见 §13）。

---

## 8. 追问续接同一会话（部分通过，附证据与缺口）

通过的部分（真实链路）：

- API：两次请求返回的 `done.session_id` 相同（`11c52913-1ae5-4ff1-a9e4-2505bc58ce58`），第二次请求复用该 id 未报 403。
- 浏览器：`localStorage.chat_session_id` 追问前后一致（`b1751eb7-…`），消息列表 4 条（两问两答），追问答案围绕「RR 平均周转时间」继续展开（截图 32）。

缺口（实测数据，非猜测）：追问时送进 LLM 的 compose prompt 里，**只有上一轮的用户问题，没有上一轮的助手回答**。证据（`t6_llm_calls.jsonl`，浏览器追问那次 `stream` 调用）：

```json
{"kind":"stream","chars":1040,"session_id":"b1751eb7-…",
 "messages":[{"role":"user","chars":38,"head":"第 3 章进程调度讲了哪些调度算法？请对比 FCFS…"},
             {"role":"user","chars":1002,"head":"请整合以下工具输出，给用户一个连贯的回答。…"}]}
```

`chars` 38 的正是第一轮提问，**第一轮 833 字的回答不在里面**。原因在 `backend/agent/nodes.py` 的 `compose_response`：它把 `final_response` 写进状态字段，但从未把 `AIMessage(final_response)` 追加回 `messages`；于是 LangGraph 检查点里只有 HumanMessage，`history = state["messages"][:-1]` 自然拼不上一轮答案。

- 影响：追问能「接着同一个线程」并且用户上一句还留着，但模型看不到自己上一轮说过什么，「沿着上面的内容」这类追问只能靠用户问题里的措辞推断。
- 性质：**既有缺陷**，不是 t1–t5 引入的（t1 的 `_initial_state` 同样只塞 HumanMessage）。修复建议：`compose_response` 返回时追加 `AIMessage(content=final_response)`（或在 `history` 里补 `final_response`），并在 `test_chat_stream.py` 加一条「第二轮 prompt 含上一轮答案」的断言。

---

## 9. 文档级联删除（真实 PG + Redis + 落盘）

原始数据：`api_verify.json` 的 `delete*` / `search*` / `chunks*` 段。

| 检查 | 结果 |
|---|---|
| 删除前检索 `进程调度 时间片轮转` | 3 条命中，全部 `os-ch3-scheduling`，最高相似度 0.7292 |
| `DELETE /api/documents/229e7de8-…` | 200 `{"document_id":"…","deleted":true}` |
| 删除后列表 | `total=0`，标题列表空 |
| 删除后同一检索 | **0 条命中**（`{"results":[]}`） |
| `document_chunks` 行数（直连 PG 查） | **3 → 0** |
| `documents` 行数（直连 PG 查） | **0** |
| `uploads/` 落盘文件数 | 7 → 8（上传后）→ 7（删除后） |
| 二次删除同一 id | 404 `{"code":404,"message":"文档不存在","trace_id":"…"}`（并发已删语义） |
| 删除后列表缓存 | 列表接口直接返回 0 篇，未命中旧缓存 |
| 非法 token 访问 | 401 `{"code":401,"message":"Invalid token","trace_id":"…"}` |

浏览器侧同样验证：确认框文案 `确定删除「os-ch3-scheduling」吗？该文档的切片与向量索引会一并删除，且不可恢复。` → 列表 1→0 + 空状态（截图 33），删除后直接调 `/api/documents/search?query=进程调度` 返回 `{"results":[]}`。

---

## 10. 登出

浏览器点击顶栏「退出」后：

- `.login__form` 可见（截图 34），`localStorage.access_token = null`、`chat_session_id = null`；
- 刷新页面后仍在登录页（没有因为残留 token 自动登录）。

---

## 11. 补充：一次性 JSON 端点未因服务化退化

`POST /api/chat/`（同一套 services 层），真实链路：

```json
{
  "status": 200, "total_s": 46.752,
  "fields": ["knowledge_points","response","selected_tools","session_id","sources"],
  "answer_chars": 378, "sources_count": 3,
  "source_titles": ["os-ch3-scheduling","os-ch3-scheduling","os-ch3-scheduling"],
  "knowledge_points": 5, "selected_tools": ["knowledge_explainer","quiz_generator"]
}
```

即 JSON 端点仍可用，`sources` 作为新字段存在（additive），未破坏原有 4 个字段。

---

## 12. 回归测试

```text
$ cd backend && .venv/Scripts/python.exe -m pytest tests/ -q
154 passed, 30 warnings in 5.68s

$ cd frontend && pnpm run test
 Test Files  11 passed (11)
      Tests  61 passed (61)
   Duration  1.84s
```

说明：

- 后端全量已不再卡在 `test_concurrent_delete_same_document_never_500`（t1 交接时提到的卡死已由 t2 修掉），5.68 s 跑完。
- 这两套测试是「内存 store + 假 LLM/假 Redis」的单元/集成测试；**真实链路证据是本文 §3–§11**，两者互补。

---

## 13. 测过但没过（如实列出）

1. **execute_tools 未达到「13 秒左右」的预期值**（实测 14.4–29.7 s）。
   - 判定：并发机制通过（墙钟=最慢单工具，3 个调用区间重叠，相对串行 1.7–2.6× 加速）；「13 s」这个绝对值不通过。
   - 原因：本轮单工具 LLM 调用本身 8.7–29.7 s，网关波动大。**建议不要把它写成验收阈值**，改成「墙钟 ≈ max(单工具) 且明显小于求和」这种不依赖网关运气的判据。

2. **追问时上一轮助手回答未进入 LLM 上下文**（§8）。
   - 判定：会话续接（session/thread）通过；「多轮上下文完整」不通过。
   - 归因：既有缺陷（`compose_response` 不回写 AIMessage），非本次改动引入，但会直接影响「追问」体验，建议单独开修。

3. **`pnpm run dev -- --port 5180` 没有按预期传端口**（pnpm 11 行为，实际起在 5173）。
   - 判定：不是产品缺陷，但文档/脚本里的这条命令不可靠；仓库内建议用 `pnpm exec vite --port 5180`。

4. **UI 脚本读取来源标题时机**导致 `ui_verify.json` 里 `sourcesUI.titles` 为空串（折叠态 `innerText` 为空）。
   - 判定：脚本问题，产品渲染经截图 29 验证正确；下次读标题应放在展开之后。

---

## 14. 没测到 / 覆盖边界

- **取消（cancel）与断流中断**：t5 用假 SSE 服务覆盖过，本轮真实链路只跑了正常完成路径（真实链路上取消要再等一次几十秒的首字，未做）。
- **流内 error 帧的真实触发**：只在单测里覆盖；本轮未人为制造流中断开。
- **流打开前的 401/403/500 envelope**：本轮验证了非法 token 的 401（非流式请求），未对 `/chat/stream` 专门构造 403（他人 session）与 500。
- **多用户并发 / 越权会话**：未测（会话归属校验由单测覆盖）。
- **学习路径 B**：只测了路径 C（选文档/不选文档）与路径 A；B（应试驱动）未跑真实链路。
- **移动端窄屏**：t4 已覆盖 640/390，本轮未重复。
- **生产形态**：未测 `SERVE_FRONTEND=true` 的同源托管、nginx/反代缓冲（`X-Accel-Buffering: no` 的实际效果）、HTTPS。
- **长会话**：只做 2 轮，未测上下文增长、检查点累积、长会话下首字延迟变化。
- **跨时段**：首 token 采样集中在 13 分钟内（12:53–13:05），没有跨高峰/低谷统计。

---

## 15. 复现步骤

```bash
# 0) 依赖：backend/.env 指向真实 PG/Redis/LLM；Playwright 已装（frontend/node_modules）

# 1) 后端（真实服务）。若要复现 §6/§7/§8 的 LLM 调用日志，用仓库外包装器：
cd backend
.venv/Scripts/python.exe /e/tmp/t6_server.py          # 等价于 uvicorn main:app --port 8400，额外写 t6_llm_calls.jsonl
# 不想用包装器也可以：
# .venv/Scripts/python.exe -m uvicorn main:app --host 127.0.0.1 --port 8400

# 2) 前端（注意端口写法）
cd frontend
pnpm exec vite --port 5180 --strictPort

# 3) 浏览器全链路（真实后端；截图写到 docs/shots，数据写到 /e/tmp/t6_data）
node e2e/t6-check.mjs

# 4) API 级采样（注册→上传→3 次 SSE 采样→删除→检索校验）
/e/code/final-speedrun/backend/.venv/Scripts/python.exe /e/tmp/t6_api_verify.py

# 5) 回归
cd backend && .venv/Scripts/python.exe -m pytest tests/ -q
cd frontend && pnpm run test
```

> `/e/tmp/t6_*.py` 是本次验收的临时脚本（未入库，避免往仓库塞一次性脚本）；仓库内的可复跑脚本是 `frontend/e2e/t6-check.mjs`，原始数据已复制到 `docs/verification-data/`。

最小 curl 复现（首帧 < 1s 可肉眼确认）：

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:8400/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"uivf891562493","password":"verify-pass-123"}' | python -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')

curl -N -X POST http://127.0.0.1:8400/api/chat/stream \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"session_id":"","message":"时间片轮转的时间片怎么选？","learning_path":"C"}'
# 立刻能看到第一行 data: {"type":"stage",...}，之后每隔几秒一条 stage，最后是 token 连发 + done
```

---

## 附录 A：一次完整 SSE 会话的原始帧（节选）

完整原文：`docs/verification-data/raw_frames.txt`（97 帧，含每帧到达时间戳；请求 13:05:12，路径 C，无文档）。

```text
# HTTP 200 content-type=text/event-stream; charset=utf-8
# t=0.004s
data: {"type":"stage","stage":"load_context","label":"加载偏好"}
# t=0.261s
data: {"type":"stage","stage":"retrieve","label":"检索文档"}
# t=0.264s
data: {"type":"sources","sources":[]}
# t=0.265s
data: {"type":"stage","stage":"extract_kp","label":"提取知识点"}
# t=6.743s
data: {"type":"stage","stage":"select_tools","label":"选择工具"}
# t=12.266s
data: {"type":"stage","stage":"execute_tools","label":"执行工具"}
# t=26.624s
data: {"type":"stage","stage":"compose","label":"组织回答"}
# t=42.607s
data: {"type":"token","text":"背景引入："}
# t=42.635s
data: {"type":"token","text":"时间片轮"}
# t=42.667s
data: {"type":"token","text":"转（RR）把就"}
…
# 共 89 个 token 帧，末帧 45.488s；正文 502 字
data: {"type":"done","session_id":"c013b9e1-…","knowledge_points":["时间片轮转调度算法","响应时间定义","最坏响应时间上界推导","时间片长度对响应时间的影响","响应时间上界公式与参数关系"],"selected_tools":["knowledge_explainer","analogy_generator","quiz_generator"]}
```

## 附录 B：数据与截图清单

原始数据（`docs/verification-data/`）：

| 文件 | 内容 |
|---|---|
| `api_verify.json` | API 侧完整数据：注册/登录/上传/列表、3 次 SSE 采样（帧时间线、token 统计、done、LLM 调用）、删除与检索校验 |
| `ui_verify.json` | 浏览器侧完整数据：注册/上传/勾选、两轮阶段与字数增长轨迹、来源、删除、登出 |
| `json_endpoint.json` | `POST /api/chat/` 一次真实调用的响应字段与耗时 |
| `raw_frames.txt` | 一次完整 SSE 的原始帧 + 每帧到达时间 |
| `t6_llm_calls.jsonl` | 计时包装器记录的每次 LLM 调用（开始时间、prompt 字符数、消息角色/长度、首块耗时、分块数） |

截图（`docs/shots/`）：`24-t6-register.png`、`25-t6-uploaded.png`、`26-t6-stage-waiting.png`、`27-t6-token-streaming.png`、`28-t6-answer.png`、`29-t6-sources.png`、`30-t6-followup-stage.png`、`31-t6-followup-token.png`、`32-t6-followup-answer.png`、`33-t6-after-delete.png`、`34-t6-logout.png`。

测试数据清理：本轮创建的 2 个账号（`vf125314`、`uivf891562493`）名下文档均为 0 篇；上传落盘文件数回到 7（与验收前一致）；真实库里其余 5 篇文档是既有数据，未触碰。
