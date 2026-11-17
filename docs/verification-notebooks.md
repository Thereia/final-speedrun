# 笔记本数据模型改造 · 真实环境验收报告（T5）

> 验收人：verifier（AgentTeams 任务 t11）  
> 验收时间：2026-11-17 16:33–16:50（Asia/Shanghai）  
> 被测对象：工作区改动（基于 `e07d4fa`，T1–T4 交付：新数据模型 + 笔记本/文件 API + 消息持久化 + 前端接真实 API）  
> 环境：真实 PostgreSQL 18.7 + pgvector（`192.168.153.129:5432`）、真实 Redis（`192.168.153.129:7000`）、真实 LLM 网关（`opencode.ai/zen/go/v1`，`deepseek-v4.1-flash`）、真实 Chromium（Playwright）  
> 原始数据：`docs/verification-data/t11-*`；截图：`docs/shots/35~43-t11-*.png`  
> 验收标准依据：`docs/adr-001-message-persistence.md` 第七节 T5

---

## 0. 一句话结论

**六项必测全部通过**：同一 PDF 上传到两个笔记本时第二次 `deduped=true` 且库里只有 1 行 `files`、1 组 `chunks`；引用计数删除（删文件 / 删笔记本两条路径）在最后一个引用消失前都不动 `files/chunks/落盘文件`，归零后才清理；两个笔记本的检索互不串味；**停掉后端再启动、重新登录后历史会话与消息照常可读**，并且模型确实读到了**自己上一轮的回答**（暗号实验 + prompt 日志双重证据）；回归 172（后端）+ 105（前端）全绿。

`category` 概念在功能层面零残留，但 grep 到 3 处死代码/过期注释（详见 §8），不影响验收，建议顺手清理。

---

## 1. 验收结论总览

| # | 验收项 | 结果 | 关键证据 |
|---|---|---|---|
| 1 | 完整链路：注册 → 建笔记本 → 上传 docx → 提问（流式逐字）→ 来源可见 → 追问 | ✅ 通过 | 阶段 0.13 s 起逐条推进；首 token 41.81 s；23 次增量采样 8→453 字；`参考来源（3）`（§3） |
| 2 | **重启服务后历史仍在** | ✅ 通过 | 杀进程重启 → 重新登录 → 会话 `2 条`、消息 2 条含 sources（API + UI 双证）；模型答出上一轮自编暗号 742916（§4） |
| 3 | **内容寻址去重** | ✅ 通过 | 第二次 `deduped=true`、同 `file_id`；PG `files` 1 行、`chunks` 1 行（未翻倍）、`notebook_files` 2 行；两个笔记本检索都命中（§5） |
| 4 | **引用计数删除** | ✅ 通过 | 删 A 后 B 仍可检索、库与磁盘不变；删 B 后 `files/chunks/notebook_files` 归零、落盘文件消失；二次删除 404（§6） |
| 5 | **笔记本隔离** | ✅ 通过 | NB1（仅 docx）提问「死锁」：来源全部是 docx，PDF 未泄漏；NB3（仅 pdf）来源只有 pdf（§7） |
| 6 | 无类别概念 | ✅ 通过（含 3 处死代码） | 上传签名/模型/接口无 `category`；死代码残留见 §8/§10 |
| 7 | 回归：后端 pytest / 前端 vitest | ✅ 通过 | `172 passed`（≥157）／`17 files, 105 tests`（≥61）；`pnpm run build` 也通过（§9） |

---

## 2. 环境与启动方式（两处为验收所需的临时适配）

```bash
# 后端：127.0.0.1:8800（真实 PG + Redis + LLM；.env 未改）
cd backend
.venv/Scripts/python.exe /e/tmp/t11_server.py    # 内部 uvicorn main:app --port 8800

# 前端：localhost:5190（vite dev）
cd frontend
pnpm exec vite --port 5190 --strictPort

# 浏览器验收（真实后端，非 mock）
node e2e/t11-flow.mjs            # 重启前
# —— 此处停掉并重启后端 ——
node e2e/t11-after-restart.mjs   # 重启后
```

1. **后端用计时包装器启动**（`E:/tmp/t11_server.py`，仓库外）：只给 `ChatClient.text/json/stream` 套一层日志，记录每次 LLM 调用的开始时间、prompt 字符数、**每条消息的 role/长度**、首块耗时与分块数（`docs/verification-data/t11-llm_calls_{before,after}_restart.jsonl`）。业务行为不变。
2. **本机 8000 → 8800 的 TCP 转发**（`E:/tmp/t11_forward.py`）：`frontend/vite.config.ts` 的 `/api` 代理写死 `localhost:8000`，本轮要求后端 8800。不改仓库配置，用本地转发接上。

> 环境备注：`pnpm run dev -- --port 5190` 在 pnpm 11 下会把 `--` 原样传给 vite（实际起在 5173），与任务书的提醒一致；本轮直接用 `pnpm exec vite --port 5190`。

---

## 3. 完整链路（Chromium + 真实 LLM）

工具：`frontend/e2e/t11-flow.mjs`（已入库，可重跑），数据：`docs/verification-data/t11-ui_flow.json`。

| 步骤 | 实测结果 |
|---|---|
| 打开 `http://localhost:5190` → 注册 `uit904668634` | 登录页 → 注册成功，落到笔记本列表；空态显示「还没有笔记本」 |
| 新建笔记本「操作系统复习（t11）」 | 卡片 1 张（截图 35） |
| 进入工作区 | 标题正确、文件 0、会话 0（截图 36） |
| 上传 `os-ch3-scheduling.docx` | 提示「已上传：os-ch3-scheduling.docx」，文件列表出现 1 篇 / `3 切片` |
| 提问 1（含「校验码」指令） | 阶段 0.13 s 起逐条出现，41.81 s 首 token，44.63 s 收尾，正文 453 字（截图 37/38） |
| 参考来源 | `参考来源（3）`，展开后标题 `os-ch3-scheduling.docx`、`第 1 片 · 相似度 51.5%`、摘要 + 展开原文（截图 39） |
| 同一 PDF 上传两次 | 第一次「已上传：os-ch4-deadlock.pdf」；第二次「已加入：os-ch4-deadlock.pdf（内容已存在，直接复用）」（截图 40） |

浏览器侧阶段时间线（点击发送后每 120 ms 采样一次 `data-stage`）：

| 相对时间 | 阶段 | 界面文案 |
|---|---|---|
| 0.13 s | `load_context` | 正在加载偏好… 已等待 0 秒（可取消） |
| 0.34 s | `extract_kp` | 正在提取知识点… |
| 11.99 s | `select_tools` | 正在选择工具… |
| 18.18 s | `execute_tools` | 正在执行工具… |
| 27.84 s | `compose` | 正在组织回答… |
| 41.81 s → 44.63 s | 逐字 | 8 → 45 → 74 → 91 → … → **453 字**（23 次增量采样） |

API 侧独立采样（同一个真实后端，不经浏览器）：

- `POST /api/notebooks/{NB3}/chat/stream`（NB3 只有 PDF）：首帧 **0.022 s**，首 token **41.121 s**，总 42.924 s，54 个 token 帧，`sources` 只有 `os-ch4-deadlock.pdf`。
- `POST /api/notebooks/{NB1}/chat/stream`（NB1 只有 docx）：首帧 **0.008 s**，首 token 55.625 s，总 58.218 s，78 个 token 帧。

原始帧样例（NB3）：

```text
data: {"type":"stage","stage":"load_context","label":"加载偏好"}
data: {"type":"stage","stage":"retrieve","label":"检索文档"}
data: {"type":"sources","sources":[{"doc_title":"os-ch4-deadlock.pdf","chunk_index":0,"score":0.6331,
        "content":"第 4 章 死锁\n死锁的四个必要条件：互斥、占有并等待、非抢占、循环等待。…"}]}
```

**结论**：流式逐字、阶段推进、来源展示在真实链路成立（首 token 依旧由网关首字延迟主导，属已知特性）。

---

## 4. 重启服务后历史仍在（本轮核心目标）

### 4.1 重启动作

```text
16:41 前：后端进程 PID 31768（8800），已有 1 个会话 2 条消息
16:41  taskkill //PID 31768 //F   → 进程退出
16:41  重新启动 .venv/Scripts/python.exe /e/tmp/t11_server.py
16:41  GET /api/health → {"status":"healthy"}；日志出现 application_startup
```

### 4.2 数据库层证据（重启后直接查真实 PG）

| 查询 | 结果 |
|---|---|
| `SELECT COUNT(*) FROM conversations`（重启后） | 2（API 实验 1 + 浏览器 1） |
| `SELECT COUNT(*) FROM messages`（重启后） | 8（4 条/会话） |
| `GET /notebooks/{NB}/conversations` | `title="请在你回答的第一行写「暗号：」加一个你自"`, `message_count=2`, `last_message_at=08:40:45` |
| `GET /notebooks/{NB}/conversations/{cid}/messages` | `user 71 字`（无 sources）→ `assistant 347 字`（**带 sources**） |
| 后端日志 `chat_turn_prepared` | `history_total=2, history_used=2`（重启后新进程，08:41:17 与 08:42:14 两次） |

### 4.3 模型确实看到了自己上一轮的回答（决定性实验）

浏览器流程里的「校验码 4821」有个致命缺陷：它出现在 Q1 的提示示例里（「例如 校验码：4821」），所以模型答出 4821 可能只是复读了**用户消息**。为此单独做了一个干净实验（`/e/tmp/t11_memory_test.py`）：

1. **重启前** Q1：要求模型「自己随机编一个 6 位数字」写在回答第一行，提示里**不含任何数字**。模型答：`暗号：742916`（`742916` 不在用户消息里，已用脚本断言 `code_also_in_user_message=false`）。
2. **重启后端**（同一进程重启动作，见 §4.1）。
3. **重启后** Q2（同一个 `conversation_id`）：「你上一轮自己编的那个暗号是多少？只回答那 6 位数字」。
   模型答：**`742916`**（6 字，完全一致）；`done.conversation_id` 与重启前相同。

LLM 调用日志（重启后这次 compose 请求，`t11-llm_calls_after_restart.jsonl`）：

```json
{"kind":"stream","chars":1350,
 "messages":[
   {"role":"user","chars":71,"head":"请在你回答的第一行写「暗号：」加一个你自己随机编的 6 "},
   {"role":"assistant","chars":347,"head":"暗号：742916\n\n进程调度的目标是在多道程序环境下合"},
   {"role":"user","chars":932,"head":"请整合以下工具输出，给用户一个连贯的回答。…"}]}
```

即：**重启后的 prompt 里，第一条 user、第二条 assistant（上一轮自己的回答，347 字）、第三条本轮指令**——历史是从 `messages` 表重建的，不是任何进程内缓存。

### 4.4 浏览器侧证据（重新登录 + 历史回填）

`frontend/e2e/t11-after-restart.mjs`：全新浏览器 context（等于换设备/重启电脑），重新登录：

| 步骤 | 实测结果 |
|---|---|
| 登录 | 笔记本卡片 1 张：`操作系统复习（t11）`，`2 个来源`（截图 41） |
| 进入工作区 | 文件 2 个；会话列表 1 条：`请先在你回答的第一行写「校验码：」加一个` · `2 条 · 11-17 08:38`（截图 42） |
| 点开会话 | 消息从后端回填：user 62 字 + assistant 406 字，assistant 带 `参考来源（3）`（截图 43 上半） |
| 追问 | 首 token 38.73 s，答 `4821`，消息数 4、会话数仍 1、`conversation_id` 不变（截图 43 下半） |

**结论**：重启不丢历史这条核心目标达成；且「上一轮回答」不仅被存下来，也真的进入了下一轮 prompt。

---

## 5. 内容寻址去重（同一 PDF → 两个笔记本）

实体：NB2「死锁专题」、NB3「死锁专题副本」（同一用户 `vfy163409`）。测试文件：`os-ch4-deadlock.pdf`（1 页，解析出 1 个切片）。

| 检查 | 第一次（NB2） | 第二次（NB3） |
|---|---|---|
| HTTP | 200 | 200 |
| `deduped` | `false` | **`true`** |
| `file_id` | `4c181e51-…-cf9173b92bce` | **同一个** `4c181e51-…` |
| `chunk_count` | 1 | 1（未新增） |

直接查真实 PG（`t11-api_verify.json`）：

```text
files（user_id=vfy163409 AND sha256=019606e1…）: 1 行
  → id=4c181e51…, original_filename=os-ch4-deadlock.pdf,
    file_path=uploads\files\4c181e51….pdf, size=1849
chunks（file_id=4c181e51…）: 1 行        ← 没有因为第二次上传翻倍
notebook_files（file_id=4c181e51…）: 2 行 ← 两个笔记本各一条引用
```

两个笔记本都能检索到该文件内容（真实 embedding + pgvector，直接调 `FileIngestionService.search`）：

| 笔记本 | 检索结果 |
|---|---|
| NB2 | `[{"doc_title":"os-ch4-deadlock.pdf","chunk_index":0,"score":0.6331}]` |
| NB3 | 同上，`score=0.6331` |

端到端：在 NB3 提问「死锁的四个必要条件是什么？」→ `sources` 帧只有 `os-ch4-deadlock.pdf`（54 个 token 帧，42.924 s）。

**去重通过。** 另：物理落盘文件的检查见 §6（`file_refcount.json`；`api_verify.json` 里的 `stored_file_exists=false` 是我第一版脚本用相对路径判断导致的误报，已在报告中改为采用修正后的数据，见 §10）。

---

## 6. 引用计数删除（两条删除路径）

### 6.1 删文件：`DELETE /notebooks/{nid}/files/{fid}`

数据：`docs/verification-data/t11-file_refcount.json`（A、B 两个笔记本共享同一 PDF）。

| 阶段 | `files` 行 | `chunks` | `notebook_files` | 落盘文件 | B 的文件列表 |
|---|---|---|---|---|---|
| 上传后 | 1 | 1 | 2 | 存在（1849 B） | 有 |
| **删 A 的文件** | 1 | 1 | 1 | **仍存在** | **仍有该文件**，B 内检索命中（score 0.6331） |
| **删 B 的文件** | **0** | **0** | **0** | **已删除** | 空 |
| 再删一次 | — | — | — | — | 404 `{"code":404,"message":"文件不在该笔记本中"}` |

### 6.2 删笔记本：`DELETE /notebooks/{nid}`（另一条代码路径）

数据：`docs/verification-data/t11-notebook_delete_refcount.json`。

| 阶段 | 剩余笔记本 | `files` | `chunks` | `notebook_files` | 落盘文件 | B 的文件列表 |
|---|---|---|---|---|---|---|
| 删笔记本 A | 1 | 1 | 1 | 1 | 存在 | 仍有（可下载/可检索） |
| 删笔记本 B | 0 | 0 | 0 | 0 | **已删除** | — |

**引用计数两条路径都通过**：引用未归零时只删关系，归零后才删 `files` 行、`chunks` 与物理文件。

---

## 7. 笔记本隔离

设计：NB1 只放 `os-ch3-scheduling.docx`（3 切片），NB2/NB3 只放 `os-ch4-deadlock.pdf`（1 切片）。在 **NB1** 里问一个只跟 PDF 有关的问题。

| 提问笔记本 | 问题 | `sources` 标题 | 判定 |
|---|---|---|---|
| NB1（仅 docx） | 死锁的四个必要条件是什么？ | `os-ch3-scheduling.docx` ×3 | **PDF 未泄漏**（`pdf_leaked_into_nb1=false`） |
| NB3（仅 pdf） | 死锁的四个必要条件是什么？ | `os-ch4-deadlock.pdf` ×1 | 只命中本笔记本 |

同时 NB1 的检索结果里 docx 存在（`docx_in_nb1=true`），说明「没命中 PDF」不是检索整体失效，而是范围被限制在本笔记本内。

**隔离通过。**

---

## 8. 无类别概念（grep 全仓库）

```bash
grep -rn "category" backend --include=*.py --exclude-dir=.venv --exclude-dir=__pycache__
grep -rn "category" frontend/src frontend/e2e --include=*.ts --include=*.vue --include=*.mjs
```

结果分类：

| 类别 | 命中 | 判定 |
|---|---|---|
| 功能残留（上传参数 / 过滤逻辑 / 模型列） | **0** | `POST /notebooks/{nid}/files` 只接 `file`；`files/chunks/notebook_files` 无 `category` 列；检索 SQL 不含分类过滤 |
| 断言「已删除」的测试 | `tests/test_notebooks_api.py:550`（`test_category_concept_is_gone_from_new_api_and_models`）；`frontend/src/tests/api-files.test.ts` | 正常，是防回退的守卫 |
| 说明性注释 | `api/files.py:6`「上传接口刻意不接收 category」；`agent/events.py:43`（旧注释，提到 category 元数据） | 前者正常，后者是**过期注释** |
| **死代码** | `backend/cache/keys.py` 的 `DOCS_LIST_KEY / DOCS_LIST_TTL`（全仓库只被自己和 `tests/test_infra.py` 引用） | 文档列表缓存已随旧链路删除，**未清理** |
| **过期脚本** | `backend/tests/e2e_full_chain.py:46` 仍向已删除的 `/documents/upload` 传 `data={"category":"课件"}` | pytest 不收集（文件名非 `test_*`），但脚本已跑不通 |

**结论**：功能层面无类别残留，验收项通过；遗留 3 处死代码/过期注释，建议清理（见 §10）。

---

## 9. 回归

```text
$ cd backend && .venv/Scripts/python.exe -m pytest tests/ -q
172 passed, 137 warnings in 8.47s          # --collect-only: 172 collected，无 skip

$ cd frontend && pnpm run test
 Test Files  17 passed (17)
      Tests  105 passed (105)
   Duration  2.82s

$ cd frontend && pnpm run build
✓ built in 1.43s                            # vue-tsc + vite，仅有 chunk >500kB 的提示
```

对照任务书基线（后端 157、前端 61）：**172 ≥ 157、105 ≥ 61**，全部通过。

---

## 10. 测过但没过 / 测试与文档自身的问题（如实列出）

1. **后端用例数 172，T3 交付记录写的是 174**（少 2 条）。当前没有任何失败或 skip，`--collect-only` 就是 172；未追查这 2 条的来源（可能是 T3 记录时的统计口径差异）。相对验收基线 157 仍然通过。
2. **浏览器流程里的「校验码 4821」不能作为「模型看到上一轮回答」的证据**：4821 出现在 Q1 的提示示例里，模型可能只是在复读用户消息。这是**测试设计缺陷**，已用 §4.3 的干净实验（自编 6 位暗号 742916 + prompt 日志）替代；产品行为本身通过。
3. **`category` 死代码 3 处**（§8）：`cache/keys.py` 的死 key、`tests/e2e_full_chain.py` 过期脚本、`agent/events.py:43` 过期注释。不阻塞验收，但属于「删了概念却没删干净」。
4. **我自己第一版脚本的误报**：`api_verify.json` 里 `stored_file_exists=false` 是因为脚本用相对路径（`uploads\files\…`）在 `E:/tmp` 下判断存在性；改用 backend 绝对路径重测（`t11-file_refcount.json`）结果为 `true`。报告已采用修正数据。

---

## 11. 没测到 / 覆盖边界

- **并发上传同一内容**（`IntegrityError` 兜底分支）：没有构造真实并发竞态；单测覆盖，真实链路未压。
- **删除笔记本时 `conversations/messages` 的级联**：DB 有 `ON DELETE CASCADE`，本轮删笔记本时未同时带会话；单测覆盖。
- **历史 token 预算截断**（`CHAT_HISTORY_MAX_TOKENS=6000` / `MIN_MESSAGES=4`）：未构造长会话触发截断。
- **跨用户越权（403/404）**：单测覆盖，本轮只用同一个用户。
- **多页 / 大 PDF 分块与 embedding 上限**：测试 PDF 只有 1 页 1 切片。
- **多 worker / 多进程并发**：单进程 uvicorn。
- **移动端窄屏**：t10 的 e2e 已覆盖 390px，本轮未重跑。
- **构建产物在浏览器里加载**：本轮前端用 dev server（5190）；build 只验证了能编译。
- **Redis 相关**：本轮链路 Redis 只承担偏好学习与限流，重启不涉及 Redis 数据，未单独验证。

---

## 12. 复现步骤

```bash
# 1) 后端 8800（真实 PG/Redis/LLM；包装器只加 LLM 调用计时日志，可换成普通 uvicorn）
cd backend
.venv/Scripts/python.exe /e/tmp/t11_server.py

# 2) 前端 5190（vite /api 代理写死 8000，需另起 8000→8800 转发）
cd frontend && pnpm exec vite --port 5190 --strictPort
python /e/tmp/t11_forward.py          # 8000 -> 8800

# 3) 去重 / 引用计数 / 隔离 / 流式（API 级，含真实 LLM 两次）
/e/code/final-speedrun/backend/.venv/Scripts/python.exe /e/tmp/t11_api_verify.py
/e/code/final-speedrun/backend/.venv/Scripts/python.exe /e/tmp/t11_file_check.py
/e/code/final-speedrun/backend/.venv/Scripts/python.exe /e/tmp/t11_notebook_delete.py

# 4) 重启前：浏览器完整链路
cd frontend && node e2e/t11-flow.mjs

# 5) 停掉后端再启动（重启验证）
#    taskkill //PID <8800 进程> //F，然后重跑第 1 步

# 6) 重启后：干净记忆实验 + 浏览器历史/追问
/e/code/final-speedrun/backend/.venv/Scripts/python.exe /e/tmp/t11_memory_test.py second
cd frontend && node e2e/t11-after-restart.mjs

# 7) 回归
cd backend && .venv/Scripts/python.exe -m pytest tests/ -q
cd frontend && pnpm run test && pnpm run build
```

最小 SQL 复核（去重与引用计数）：

```sql
-- 去重：同一用户同一内容只有一行
SELECT id, sha256, original_filename, file_path FROM files
 WHERE user_id='<user>' AND sha256='019606e1…';

-- 切片不翻倍
SELECT COUNT(*) FROM chunks WHERE file_id='<file_id>';

-- 关系数 = 引用它的笔记本数
SELECT COUNT(*) FROM notebook_files WHERE file_id='<file_id>';
```

---

## 附录 A：数据文件清单（`docs/verification-data/`）

| 文件 | 内容 |
|---|---|
| `t11-ui_flow.json` | 浏览器完整链路：注册/建本/上传/两轮阶段性采样/来源/去重提示/会话 id |
| `t11-ui_after_restart.json` | 重启后：重新登录、历史会话列表、消息回填、追问（含后端历史接口原始响应） |
| `t11-api_verify.json` | API 侧：去重 SQL、两个笔记本检索、NB3/NB1 流式帧与来源、引用计数、清理 |
| `t11-file_refcount.json` | 删文件路径的引用计数（含物理文件存在性，绝对路径判断） |
| `t11-notebook_delete_refcount.json` | 删笔记本路径的引用计数 |
| `t11-memory_state.json` | 重启前 Q1：「暗号 742916」及是否出现在用户消息中的断言 |
| `t11-memory_second.json` | 重启后 Q2：答案 `742916`、同一 conversation、历史消息摘要 |
| `t11-llm_calls_before_restart.jsonl` | 重启前每次 LLM 调用的 prompt 形状（role/长度/首块耗时） |
| `t11-llm_calls_after_restart.jsonl` | 重启后同上；含「user → assistant（上一轮回答）→ user」三段证据 |

## 附录 B：截图清单（`docs/shots/`）

| 截图 | 说明 |
|---|---|
| `35-t11-home.png` | 新建笔记本后的卡片列表 |
| `36-t11-workspace.png` | 工作区骨架（文件 / 会话 / 对话） |
| `37-t11-stream-stage.png` | 提问后阶段文案（加载偏好/提取知识点…） |
| `38-t11-stream-token.png` | 逐字输出中的界面 |
| `39-t11-answer-sources.png` | 完整回答 + 参考来源展开（标题/第 1 片/相似度 51.5%/原文） |
| `40-t11-dedup-feedback.png` | 同一 PDF 第二次上传：`已加入…（内容已存在，直接复用）` |
| `41-t11-after-restart-home.png` | 重启后重新登录：卡片与来源数仍在 |
| `42-t11-after-restart-history.png` | 重启后进入笔记本：文件 2 个、会话 `2 条 · 11-17 08:38` |
| `43-t11-after-restart-followup.png` | 重启后点开会话：历史消息回填 + 追问答出 4821 |

## 附录 C：测试数据与副作用清理

- 本轮创建 5 个测试用户（`vfy163409`、`vfyf163738`、`vfyn163846`、`vfym163949`、`uit904668634`）及其笔记本/文件/会话，验收后已全部删除。
- 开发库恢复到验收前状态：`notebooks=5 / files=5 / chunks=13 / conversations=0 / messages=0`（清理前后对照见 §4 与清理脚本输出）。
- 新增测试素材 `backend/tests/fixtures/os-ch4-deadlock.pdf`（1.8 KB，PyMuPDF 生成的中文单页 PDF），顺带把 ROADMAP 里「PDF 解析端到端从未验证」这条缺口补上了。
