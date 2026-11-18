# 破坏性测试报告（第二轮）：Final Speedrun

> 测试时间：2026-11-18 15:36–16:06（Asia/Shanghai）
> 被测地址：`http://localhost:5173`（前端）+ `http://localhost:8000/api`（后端）
> 测试身份：破坏性 QA，只注册自己的两个测试账号，不启动/重启/关闭服务，不直连数据库
> 交付物：本报告、`frontend/e2e/review-tester2-*.mjs`、`frontend/shots/review-tester2/`（37 张截图 + `_data/results.jsonl` 141 条原始观察）
> 口径：**只写实际复现出来的问题**。未复现的写在「未能复现/未验证」，不凭代码猜测当结论；原因猜测均标注「（猜）」。

---

## 0. 结论摘要

| 严重级别 | 数量 | 问题 |
|---|---|---|
| 阻断 | 0 | — |
| 严重 | 0 | — |
| 一般 | 4 | ① 损坏/伪造文档解析失败返回 500；② 超长文件名 500；③ 解析失败的 .pdf 落盘孤儿文件；④ 5 万字符提问走 SSE error 帧并透出上游 400 原文 |
| 轻微 | 1 | ⑤ 历史会话的「本轮流程」刷新后丢失「· N 个工具」与工具列表 |

**A~K 的核心新逻辑基本是好的**：笔记本隔离（A）全绿；内容寻址去重与引用计数删除（B）全绿；文件启停（C）全绿，且停用状态刷新后仍保持、同一文件在不同笔记本之间互不影响；历史会话/刷新持久化（D）、时间显示（E）、token 自动续期（F）、流式边界（G）、鉴权与参数边界（J）、响应式（K）都通过。问题集中在**上传失败路径的错误码/清理**和**超长输入的边界**，以及一处「同一条消息刷新前后摘要不一致」的小缺陷。

### 0.1 必须先说的环境事故（不计入问题清单）

15:42 左右，我第一次上传 505 字符文件名时请求挂了 180 秒，随后 `GET /api/health` 返回 `000`（连接被拒）。当时后端 8000 端口无监听。父级随后确认：**8000 是 IDE 调试器拉起的进程，撞到未捕获异常后被调试器冻结，已替换成干净实例**；15:49:22 新进程起来，health 恢复 200。

按约定，这段时间内所有 `status 0 / fetch failed` 的观察**全部归为「环境不可用，未验证」，不计入问题清单**，涉及：

- `upload-long-filename` 第一次（180s 超时）
- `upload-concurrent-3`、`upload-serial-3`、`upload-foreign-notebook`、`upload-no-extension`、`upload-empty-filename` 第一次（全部 `status 0`）

服务恢复后我逐项重跑：并发 3 次、串行 3 次、跨账号上传、无扩展名、空文件名全部通过；505 字符文件名复现为** 264ms 的 500**（不再是挂起），说明第一次的挂起是环境，500 是产品。**原始 `results.jsonl` 里这几条被标成 `confirmed` 的记录以本报告为准，均已剔除。**

---

## 1. 怎么测的

| 项 | 内容 |
|---|---|
| 浏览器 | Playwright Chromium 1.65（`frontend/node_modules`），默认视口 1440×900，时区 `Asia/Shanghai`，语言 zh-CN |
| 账号 | `qat2_a_20261118074045`、`qat2_b_20261118074045`，密码 `Review2#2026`（只注册这两个） |
| 素材 | 用 python-docx 生成带唯一标记的 `alpha.docx` / `dedupe.docx` / `traversal.docx` / `concurrent.docx` / `longname.docx`；用 PyMuPDF 生成 `valid.pdf`；另造 0 字节、随机字节 `.docx`、zip 改名 `.pdf` |
| 脚本 | `frontend/e2e/review-tester2-00`~`10`、`99`，按 A~K 分阶段；每个脚本异常前先 `GET /api/health` |
| 接口验证 | 直接 `fetch` 打 `:8000/api`，SSE 用 `sources` 帧判断检索范围（收到即断开，避免每次等 30~60s 生成） |
| 真实问答 | 只有 D 需要完整回答，等待 131.5s；其余流式请求在首帧/首阶段后取消 |
| 数据清理 | 最后删除 6 个 A 笔记本 + 1 个 B 笔记本（全部 204），删 3 个孤儿文件；`uploads/files` 已回到测试前的 10 个文件 |

---

## 2. 确认的问题

### P1 ·【一般】损坏 / 伪造文档解析失败返回 500，而不是可读的 4xx

**复现步骤（API）**

1. 注册并登录任意账号，建一个笔记本（`POST /api/notebooks`）。
2. 上传随机字节改名 `.docx`：
   ```bash
   curl -i -X POST http://localhost:8000/api/notebooks/<notebook_id>/files \
     -H "Authorization: Bearer <access_token>" \
     -F "file=@random.docx;type=application/octet-stream"
   ```
3. 上传 zip 改名 `.pdf`：
   ```bash
   curl -i -X POST http://localhost:8000/api/notebooks/<notebook_id>/files \
     -H "Authorization: Bearer <access_token>" \
     -F "file=@zip-renamed.pdf;type=application/pdf"
   ```

**实际**

- 两次都返回 **HTTP 500**，响应统一为：
  ```json
  {"code":500,"message":"Internal Server Error","trace_id":"5bc2bad0-b620-4653-b885-80ce8b788efe"}
  ```
  另一次 `trace_id=9695c024-a9f9-41a3-b049-a47099ad34ba`。
- 两次请求前后 `GET /api/health` 都是 200，**不是环境问题**；服务恢复后重跑仍稳定复现（44ms / 34ms）。
- UI 侧同样：在「A-上传边界」里选 `random.docx`，上传区红字显示英文 **`Internal Server Error`**（见 [ui-random-docx-error.png](../frontend/shots/review-tester2/ui-random-docx-error.png)）。

**期望**：`400/422`，并给可操作的中文提示，例如「文档已损坏或不是有效的 DOCX / PDF，无法解析」，不应把框架 500 原样丢给用户。

**证据**：HTTP 状态与响应体如上；`_data/results.jsonl` 中 `retest-random-docx`、`retest-zip-pdf`；截图 [ui-random-docx-error.png](../frontend/shots/review-tester2/ui-random-docx-error.png)。

**原因猜测（猜）**：`parsers/` 里的解析异常（`python-docx` / PyMuPDF）没有被映射成 `ValidationError`，一路冒泡到全局异常处理器，最终落到通用 500 分支。

---

### P2 ·【一般】超长文件名（505 字符）返回 500

**复现步骤**

1. 构造文件名 `'超长文件名'.repeat(100) + '.docx'`（505 字符 / 1505 字节），内容是一份合法 docx。
2. `POST /api/notebooks/<id>/files`，multipart 字段名 `file`，filename 用上面这串。

**实际**

- **HTTP 500**，响应 `{"code":500,"message":"Internal Server Error","trace_id":"8ea50cbf-d12a-4ce2-869b-aa867fc71114"}`，耗时 264ms；请求前后 health 均 200。
- 没有落盘残留（这次清掉了），说明失败发生在写库阶段，不是解析阶段。

**期望**：`422`（例如「文件名过长，最多 500 字符」），或在入口截断并在响应里说明；不应 500。

**证据**：`_data/results.jsonl` 的 `retest-long-filename`；HTTP trace 如上。

**原因猜测（猜）**：`files.original_filename` 是 `String(500)`，服务层没有对 `safe_name` 做长度校验；`ingest` 里 flush 触发 asyncpg 的字符串截断异常，被全局处理器折叠成 500。

---

### P3 ·【一般】解析失败的 .pdf 在磁盘留下孤儿文件（引用计数无法回收）

**复现步骤**

1. 按 P1 上传 zip 改名 `.pdf`（142 字节，PyMuPDF 打不开）。
2. 记录 `backend/uploads/files` 目录前后差异。
3. 再上传一次同样的 zip 改名 `.pdf`。

**实际**

- 每次 500 之后目录里都会多一个 `uploads/files/<uuid>.pdf`（142 字节）；两次分别留下：
  - `7afdbf98-7621-4137-928b-e3820dd0335a.pdf`
  - `dae798c9-a5cd-4eb4-9034-0002cd607f9f.pdf`
- 用 A 的 6 个笔记本详情逐个查询，**没有任何 `files` 记录引用这两个 id**（`referenced=false`），即 API 永远删不到它们。
- 同样的随机字节 `.docx` 失败后没有残留（说明不是所有解析失败都泄漏，`.pdf` 这条路径稳定泄漏）。

**期望**：解析失败时删除已落盘文件（`_remove_stored_file` 应真正生效），失败上传不应留下无法通过任何接口清理的垃圾文件。

**证据**：`_data/results.jsonl` 的 `H-orphan-files`；清理前目录与实际文件大小 142B；两个 uuid 均不在任何笔记本文件列表里。

**原因猜测（猜）**：PyMuPDF 打开失败的窗口期内文件句柄未释放，Windows 上 `unlink` 抛 `PermissionError`/`OSError`，而 `_remove_stored_file` 把这个异常吞掉只记日志，于是文件留了下来。

---

### P4 ·【一般】5 万字符提问：SSE 返回 error 帧，界面透出上游 400 原文

**复现步骤**

1. 在任意笔记本新开对话，输入 `'测'.repeat(50000)`（5 万字符），发送。
2. 或直接打：
   ```bash
   curl -N -X POST http://localhost:8000/api/notebooks/<id>/chat/stream \
     -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
     -d '{"message":"<50000 个 测>","learning_path":"C"}'
   ```

**实际**

- HTTP 200 打开流，收到 2 个 `stage` 帧后收到 **`error` 帧**：
  ```json
  {"type":"error","message":"对话失败: Error code: 400, with error text {\"error\":{\"code\":\"1210\",\"message\":\"API 调用参数有误，请检查文档。\"}}"}
  ```
- 两次独立复现（957ms 内就失败，不是超时）；请求前后 `GET /api/health` 都是 200。
- UI 顶部错误条原样显示这段英文 + 上游 JSON（[ui-50k-error.png](../frontend/shots/review-tester2/ui-50k-error.png)），用户既看不懂也不知道该做什么；用户那条 5 万字符消息仍留在会话里。
- 对照组：UI 的 textarea 能正常接收 5 万字符（`len=50000`，发送按钮可用，[ci-08-50kinput.png](../frontend/shots/review-tester2/ci-08-50kinput.png)），问题出在提交后的链路。

**期望**：在请求入口设上限（如 1 万字符）并返回 `422`/`error` 帧里给中文提示「问题过长，请精简后重试」；或对超长输入截断后再送 embedding。不要透出上游错误原文。

**证据**：`_data/results.jsonl` 的 `I-50k-api`、`I-50k-repro`、`I-50k-ui-error`；截图 [ui-50k-error.png](../frontend/shots/review-tester2/ui-50k-error.png)。

**原因猜测（猜）**：`ChatRequest.message` 没有长度约束；`retrieve_documents` 把整段用户消息直接送 embedding，上游拒绝后异常冒泡；`_sse_frames` 用 `str(e)` 拼错误帧，于是把 provider 的 400 正文也带了出来。

---

### P5 ·【轻微】历史会话的「本轮流程」刷新后少了「· N 个工具」和工具列表

**复现步骤**

1. 在一个笔记本里完成一轮真实问答（会用到 2 个工具）。
2. 观察这条新回答的流程框：折叠态是 **「本轮流程 6 个阶段 · 2 个工具」**，展开后底部有「用到工具：…」（[ui-05-trace-expanded.png](../frontend/shots/review-tester2/ui-05-trace-expanded.png)）。
3. 刷新页面，或点左侧历史会话重新打开同一段对话。
4. 再看流程框：折叠态变成 **「本轮流程 6 个阶段」**，展开后只有 6 条阶段，没有「用到工具」这一行（[ui-16-history-trace-expanded.png](../frontend/shots/review-tester2/ui-16-history-trace-expanded.png)）。

**实际**

- 同一条消息在「刚生成」与「从历史加载」两种状态下摘要不一致：`6 个阶段 · 2 个工具` → `6 个阶段`。
- `GET /api/notebooks/{id}/conversations/{cid}/messages` 返回的 assistant 字段只有 `role, content, created_at, sources, stages`，**没有 `selected_tools`**。

**期望**：同一条消息刷新前后展示一致；工具列表也应从历史恢复（至少摘要里的「N 个工具」不能丢）。

**证据**：`_data/results.jsonl` 的 `D-history-tools-missing` / `D-history-trace-expanded`；截图 [ui-05-trace-expanded.png](../frontend/shots/review-tester2/ui-05-trace-expanded.png) 与 [ui-16-history-trace-expanded.png](../frontend/shots/review-tester2/ui-16-history-trace-expanded.png)；API 证据：
```json
{"created_at":"2026-11-18T07:55:51.628853+00:00",
 "stages":["加载偏好","检索文档","提取知识点 · 基于 1 段检索结果","选择工具 · 5 个知识点","执行工具 · 计划执行 2 个工具","组织回答 · 整合 2 个工具结果"],
 "assistantKeys":["role","content","created_at","sources","stages"],
 "hasSelectedToolsField":false}
```

**原因猜测（猜）**：`messages` 表只持久化了 `stages`，`selected_tools` 只存在于流式 `done` 帧与前端内存；`MessageItem` 也没有这个字段，所以历史回填时 `traceSummary()` 拿不到工具数量。

---

## 3. 验证通过的项（A~K）

### A. 笔记本隔离：通过

用 A 的 token 直接打 B 的 `notebook_id / file_id / conversation_id`，全部被拒：

| 请求 | 结果 |
|---|---|
| `GET /notebooks/{B}` | 403 `无权访问该笔记本` |
| `PATCH /notebooks/{B}` | 403 |
| `DELETE /notebooks/{B}` | 403 |
| `GET /notebooks/{B}/conversations` | 403 |
| `POST /notebooks/{B}/chat`（JSON） | 403 |
| `POST /notebooks/{B}/chat/stream` | 403 |
| `PATCH/DELETE /notebooks/{B}/files/{B-file}` | 403 |
| `POST /notebooks/{B}/files`（上传） | 403 |
| A 用自己的笔记本 + B 的 `file_id`（PATCH/DELETE） | 404 `文件不在该笔记本中` |
| A 用自己的笔记本 + B 的 `conversation_id`（读消息 / 续聊） | 404 `会话不存在` |
| B 的 token 反向访问 A 的笔记本 / 会话列表 | 403 |
| `GET /preferences/{B-username}` | 403 `无权访问他人偏好` |

越权尝试后重新查 B：标题仍是「B-隔离测试」、`valid.pdf` 仍在且 `is_enabled=true`；A 的笔记本列表（6 个）不含 B 的 notebook_id。响应体里没有出现 B 的标题/文件名。

### B. 内容寻址去重：通过

- 同一份 `dedupe.docx` 传到 A 的两个笔记本：第二次 `HTTP 200 {"deduped":true,"file_id":"07b8ff50-…","chunk_count":1}`。
- 两个笔记本的 `file_id` 完全相同，且各自有一条 `notebook_files` 关系（默认勾选）。
- 两个笔记本分别做检索，`sources` 都包含 `dedupe.docx`。
- 从 A1 删除：`204`；A1 列表变空、A1 检索不到；A2 列表仍有该文件、A2 检索仍命中。
- 把同一内容重新传回 A1：仍返回 `deduped=true`，A1 检索恢复。
- UI 第二次上传提示：**「已加入：dedupe.docx（内容已存在，直接复用）」**（[misc-01-dedup-feedback.png](../frontend/shots/review-tester2/misc-01-dedup-feedback.png)）；同一笔记本重复上传不会多出重复条目。
- 并发 3 次上传同一内容（服务恢复后重跑）：`200,200,200`，`deduped=false,true,true`，文件数只 +1。
- 串行再传 3 次（不同文件名）：全部 `200` 且 `deduped=true`。

### C. 文件启停开关：通过（含额外验证）

- 默认勾选：`is_enabled=true`，UI checkbox `checked=true`。
- 取消勾选：`PATCH ... {"enabled":false}` → `204`；文件**仍在列表**，`is_enabled=false`，meta 显示「1 切片 · 已停用，不参与检索」；检索 `sources` 为空。
- 重新勾选：`204`；检索恢复含 `alpha.docx`。
- **双文件场景**：笔记本里同时有 `dedupe.docx + alpha.docx`，停用 `dedupe.docx` 后检索只剩 `alpha.docx`，另一个文件不受影响；停用文件仍在列表且切片数不变。
- **跨笔记本独立性**：同一 `file_id` 在 A1 停用，A2 仍能检索到；A1 停用不影响 A2。
- **刷新后持久**：停用后刷新页面，checkbox 仍为未勾选、meta 仍显示已停用（ROADMAP 里标为「未验证」的这一点，本轮验证为**保持**）。
- 截图：[ci-01-toggle-on.png](../frontend/shots/review-tester2/ci-01-toggle-on.png) → [ci-02-toggle-off.png](../frontend/shots/review-tester2/ci-02-toggle-off.png) → [ci-03-toggle-off-after-reload.png](../frontend/shots/review-tester2/ci-03-toggle-off-after-reload.png) → [ci-04-toggle-on-again.png](../frontend/shots/review-tester2/ci-04-toggle-on-again.png)。

### D. 历史会话与持久化：通过（除 P5 的轻微差异）

- 一次完整真实问答耗时 **131.5s**（首字慢是 ROADMAP 里已知的 P0，不属于本轮新逻辑的问题清单），回答正文以「Alpha 笔记本专用材料」开头。
- 刷新页面后工作区自动恢复，用户消息与助手消息都在（[ui-06-after-reload.png](../frontend/shots/review-tester2/ui-06-after-reload.png)）。
- 点左侧历史会话，消息回填；展开「本轮流程」能看到 6 个阶段，其中带真实数字：
  - 「提取知识点 · 基于 1 段检索结果」
  - 「选择工具 · 5 个知识点」
  - 「执行工具 · 计划执行 2 个工具」
  - 「组织回答 · 整合 2 个工具结果」
- `GET .../conversations` 返回 `message_count=3`、`last_message_at`；`GET .../messages` 的 assistant `stages` 与界面一致，`created_at` 带 `+00:00`。
- **跨进程重启持久化（顺带验证）**：A/B 的笔记本与 B 的会话创建于 15:40–15:41，后端在 15:49:22 被外部重启后，这些数据仍能正常读取（B 的旧 `conversation_id` 在重启后仍有效）。这不是我主动重启的受控实验，但确实经历了真实进程重启。

### E. 时间显示：通过

- 同一轮问答：提问时本地 `15:53`；新消息气泡显示 `15:53`；完整回答完成时 `15:55`，历史消息显示 `15:55`；会话列表显示 `11-18 15:55`。
- 用脚本计算：历史用户消息与完成时刻差 `-2` 分钟（因为用户消息是 15:53 发的）、assistant 与 `0` 分钟、会话列表与 `0` 分钟；**没有 8 小时偏差**（[ui-08-history-times.png](../frontend/shots/review-tester2/ui-08-history-times.png)）。
- 接口层 `created_at` 为 `2026-11-18T07:55:51.628853+00:00`，带 UTC 标记，前端换算正确。
- 备注：笔记本卡片的 `created_at/updated_at` 仍是不带时区的 naive 字符串（`2026-11-18T07:40:46.461418`），但卡片只显示日期，当前 15:xx 不会表现出 8 小时偏差；见第 4 节「未验证/风险」。

### F. 登录态自动续期：通过

- 工作区里删掉 `localStorage.access_token`、保留 `refresh_token`，点发送（流式 `fetch`）：
  - 网络出现 **1 次 `POST /api/auth/refresh` → 200**；
  - `localStorage.access_token` 被写回新值；
  - 页面仍在工作区，没有回登录页；
  - 取消本轮后 UI 正常（[ui-09-after-refresh-token.png](../frontend/shots/review-tester2/ui-09-after-refresh-token.png)）。
- axios 链路（点「← 返回笔记本」触发 `GET /notebooks`）同样：refresh 200、回到列表、token 写回（[ui-10-axios-refresh.png](../frontend/shots/review-tester2/ui-10-axios-refresh.png)）。
- 连续两次删 access 都能续期成功，说明 refresh token 轮换后链路可用。

### G. 流式对话边界：通过

| 动作 | 结果 |
|---|---|
| 快速双击发送 | `/chat/stream` 请求数 = **1** |
| 连按 Enter 五次 | `/chat/stream` 请求数 = **1** |
| 生成中再输入并按 Enter | 请求数保持 **1**，发送按钮已变成「取消」，textarea 仍可编辑（[misc-02-send-while-loading.png](../frontend/shots/review-tester2/misc-02-send-while-loading.png)） |
| 生成到一半刷新 | 刷新后 health 200；不卡在「已等待…」，输入框可用，页面恢复（[ui-11-before-midstream-reload.png](../frontend/shots/review-tester2/ui-11-before-midstream-reload.png) → [ui-12-after-midstream-reload.png](../frontend/shots/review-tester2/ui-12-after-midstream-reload.png)） |
| 生成到一半关闭标签 | 关闭后 health 200；新开页面可正常加载（[ui-13-after-tab-close.png](../frontend/shots/review-tester2/ui-13-after-tab-close.png)） |

取消/中断不会污染下一条：取消后还能正常发送（见 F 的取消操作）。

### H. 文件上传边界：部分通过（问题见 P1/P2/P3）

| 输入 | 结果 |
|---|---|
| 0 字节 `.docx` / `.pdf` | 422 `文件内容为空`（符合预期） |
| 无扩展名 `noext` | 422 `只支持 PDF 和 DOCX 格式` |
| 空文件名 | 422 参数校验错误（没有 500） |
| `../../etc/passwd.docx` | 200；返回标题 `passwd.docx`；`uploads/etc`、`E:/etc` 等位置均无越界文件 |
| `..\\..\\evil.docx`（反斜杠） | 200；返回标题 `evil.docx`；同一内容命中 dedup |
| 随机字节 `.docx` | 500（P1） |
| zip 改名 `.pdf` | 500 + 孤儿文件（P1/P2） |
| 505 字符文件名 | 500（P2） |
| 同一内容并发上传 3 次 | 200,200,200；1 个 `deduped=false`、2 个 `true`；文件数 +1 |
| 同一内容串行再传 3 次 | 全部 200 且 `deduped=true` |
| A 往 B 的笔记本上传 | 403，不落文件 |
| 0 字节 / 超长文件名之后 health | 均 200（不是环境） |

### I. 输入与渲染：通过（除 P4）

- 空输入 / 纯空格：发送按钮 `disabled`，按 Enter 不产生 `/chat/stream` 请求（0 个）。
- 5 万字符：textarea 能输入、按钮可用（[ci-08-50kinput.png](../frontend/shots/review-tester2/ci-08-50kinput.png)）；提交后的错误见 P4。
- 用户消息含 `<script>alert(1)</script><img src=x onerror=alert(1)> مرحبا 中文 🔥 零宽/RTL`：消息按纯文本渲染，DOM 无 `script`/`img`，无 alert 弹窗（[ci-05-xss-user-message.png](../frontend/shots/review-tester2/ci-05-xss-user-message.png)）。
- 真实渲染器 `/src/lib/markdown.ts`（在浏览器里直接 import 产品模块测）：
  - `<script>` / `<img onerror>` / `<table>` 全部转义；
  - `[x](javascript:alert(1))` 不产出可点击的 javascript 链接；
  - 未闭合 ``` 代码块 → `<pre><code>`，不吞后续内容；
  - 未闭合 `\(` → 按普通文本输出，不抛异常、不出现 katex-error（Markdown 把 `\(` 转义成 `(`，属正常转义行为，不算缺陷）；
  - 30 列表头 × 60 行表格 → 6ms 渲染完成，无异常。
- 笔记本标题 `<img src=x onerror=alert(1)> 标题`：卡片按纯文本显示，DOM 无 `img`（[ci-07-notebook-title-xss.png](../frontend/shots/review-tester2/ci-07-notebook-title-xss.png)）。
- 文件名 `<img src=x onerror=alert(1)>.docx`：文件列表按纯文本显示，无 `img` 元素（[misc-03-filename-xss.png](../frontend/shots/review-tester2/misc-03-filename-xss.png)）。
- 控制台无 `pageerror`、无未捕获异常。

### J. 越权与鉴权：通过

| 请求 | 结果 |
|---|---|
| 不带 `Authorization` 打 `GET /notebooks` | 401 `{"code":401,"message":"Not authenticated"}` |
| Bearer 乱码（`not-a-jwt` / `a.b.c`） | 401 `Invalid token` |
| refresh token 当 access 用 | 401 `Wrong token type` |
| access token 传给 `/auth/refresh` | 401 `Wrong token type` |
| 不存在的 UUID 笔记本 | 404 `笔记本不存在` |
| 非 UUID 字符串（notebook / file / conversation） | 404（没有 500） |
| 不存在的 conversation UUID | 404 `会话不存在` |
| localStorage 里 access 乱码 + refresh 有效 | 自动 refresh 200、继续使用、不踢回登录页（[jui-01-garbage-access-valid-refresh.png](../frontend/shots/review-tester2/jui-01-garbage-access-valid-refresh.png)） |
| access + refresh 都乱码 | refresh 401 → 清理两个 token → 回登录页，不白屏、无死循环（[jui-02-garbage-both.png](../frontend/shots/review-tester2/jui-02-garbage-both.png)） |

### K. 响应式：通过

| 视口 | 结果 |
|---|---|
| 320×640 | 首页/工作区/登录页 `scrollWidth = innerWidth`，横向溢出 0；标题与「N 个文件」不重叠；侧栏与对话区不重叠；输入框可见 |
| 390×844 | 同上，溢出 0 |
| 720×450（等价 1440 屏 200% 缩放） | 同上，溢出 0；移动断点生效（侧栏在上、对话在下） |

截图：[K-w320-home.png](../frontend/shots/review-tester2/K-w320-home.png)、[K-w320-workspace.png](../frontend/shots/review-tester2/K-w320-workspace.png)、[K-w320-login.png](../frontend/shots/review-tester2/K-w320-login.png)、[K-w390-home.png](../frontend/shots/review-tester2/K-w390-home.png)、[K-w390-workspace.png](../frontend/shots/review-tester2/K-w390-workspace.png)、[K-zoom200-home.png](../frontend/shots/review-tester2/K-zoom200-home.png)、[K-zoom200-workspace.png](../frontend/shots/review-tester2/K-zoom200-workspace.png)。

---

## 4. 未能复现 / 未验证 / 只作观察

1. **受控的后端重启持久化**：按规则不能重启服务，没做受控实验。但测试期间后端确实被外部重启过一次（15:49:22），重启前创建的笔记本、文件、B 的会话在重启后可正常读取——这算一次「顺带」验证，不等同于受控验收。
2. **浏览器后退**：`page.goBack()` 从工作区退到了 `about:blank`。这是 Playwright 新建页面时把 `about:blank` 作为历史条目的测试工件；真实浏览器新标签页打开应用时通常没有上一条历史，后退会是无操作。**因此没有把它算成产品问题**，只保留截图 [ui-14-after-back.png](../frontend/shots/review-tester2/ui-14-after-back.png) 和不作为结论的记录。
3. **笔记本时间字段的时区**：`GET /notebooks` 的 `created_at/updated_at` 仍是不带时区的 `2026-11-18T07:40:46.461418`。卡片只显示日期，今天 15:xx 看起来正确；但如果用户在**本地 00:00–08:00** 建笔记本，前端按本地解析可能显示成前一天。**本次没有复现**（不能改系统时钟），故不计入问题清单，仅作为风险提示。会话列表与历史消息的时间已正确（见 E）。
4. **跨天时间格式**：当前时间在当天，未验证「跨天补日期」分支。
5. **取消/刷新后的半截会话**：取消一轮提问后，用户消息已落库、assistant 不落库；刷新后该会话只剩一条用户消息，且「已取消本次提问」提示不再显示。这是取消语义的自然结果，未列为缺陷，但报告里留档（会话列表可见多条「1 条」记录）。
6. **未闭合 `\(` 的反斜杠被 Markdown 吃掉**：`\(x^2` 渲染成 `(x^2`。这是 markdown-it 的反斜杠转义规则，不是渲染崩溃；不列为缺陷。
7. **P1/P2 的 500 响应没有把 trace_id 带给用户**：接口 envelope 里有 `trace_id`，但 UI 只显示 `Internal Server Error`。这并入 P1 的 UX 影响，不单列。

---

## 5. 清理结果

- 删除 A 的 6 个笔记本、B 的 1 个笔记本：全部 `204`；删除后 `GET /api/notebooks` 两边都返回 `{"notebooks":[]}`。
- 删除测试期间产生的 3 个孤儿文件：
  - `7afdbf98-7621-4137-928b-e3820dd0335a.pdf`
  - `dae798c9-a5cd-4eb4-9034-0002cd607f9f.pdf`
  - `d230fa5f-c582-4139-be8a-d8ae58c21f99.docx`（第一次环境冻结时留下的）
- `backend/uploads/files` 最终剩余 10 个文件，与测试前完全一致（均为其它会话/历史数据，未触碰）。
- 删除生成的 `frontend/e2e/_review-tester2-fixtures/`；测试脚本 `review-tester2-*.mjs` 与截图保留，便于复现。
- 账号 `qat2_a_20261118074045` / `qat2_b_20261118074045` 保留——产品没有删除账号入口。
- 清理后 `GET /api/health` 仍为 200。

---

## 6. 复现入口

| 脚本 | 覆盖 |
|---|---|
| `frontend/e2e/review-tester2-00-setup.mjs` | 两个账号、7 个笔记本、素材上传 |
| `frontend/e2e/review-tester2-01-isolation.mjs` | A（隔离） |
| `frontend/e2e/review-tester2-02-dedup-toggle.mjs` | B（去重）、C（启停，接口层） |
| `frontend/e2e/review-tester2-03-upload-edges.mjs` | H 首次运行（其中 505 字符文件名与并发/串行被环境冻结污染，结果作废） |
| `frontend/e2e/review-tester2-03b-upload-retest.mjs` | H（0 字节/损坏/zip/超长名/并发/串行）复测 |
| `frontend/e2e/review-tester2-04-authz-deep.mjs` | A/J 加深、C 双文件 |
| `frontend/e2e/review-tester2-05-ui-core.mjs` | D/E/F/G |
| `frontend/e2e/review-tester2-05b-j-ui.mjs` | J 的浏览器侧 token 篡改 |
| `frontend/e2e/review-tester2-06-ui-toggle-input.mjs` | C-UI、I |
| `frontend/e2e/review-tester2-07-responsive.mjs` | K |
| `frontend/e2e/review-tester2-08-misc-ui.mjs` | B 的 UI 提示、G 生成中再发、文件名渲染 |
| `frontend/e2e/review-tester2-09-final-checks.mjs` | 跨笔记本开关、孤儿文件、token 类型、D/E 服务端证据、5 万复现 |
| `frontend/e2e/review-tester2-09b-history-trace.mjs` | P5 截图留证 |
| `frontend/e2e/review-tester2-10-ui-errors.mjs` | 5 万字符/损坏文档的 UI 错误原文 |
| `frontend/e2e/review-tester2-99-cleanup.mjs` | 清理 |

原始观察（141 条）在 `frontend/shots/review-tester2/_data/results.jsonl`；环境事故相关的 9 条 `env` 与报告正文的「环境不可用」一一对应。
