# Final Speedrun

上传自己的课程资料，**只根据资料**回答问题的学习助手（NotebookLM 式）。单仓应用：FastAPI + LangGraph + PostgreSQL/pgvector + Vue 3，前后端同源部署。

> 状态：核心流程可用；首次真实链路基线见 [docs/e2e-baseline.md](docs/e2e-baseline.md)。已知最大缺陷是**回答的证据链**——会说出「材料未给出」，而同一屏的知识点里就摆着原文。原因和计划见 [docs/ROADMAP.md](docs/ROADMAP.md)。

## 功能

| 能力 | 说明 |
|---|---|
| 资料入库 | PDF / DOCX 上传 → 解析 → 按字符切片 → 智谱 embedding-3（2048 维）→ pgvector |
| 笔记本 | 资料归属笔记本；同一文件可进多个笔记本（内容寻址去重，第二次不重新解析/向量化） |
| 笔记本内检索 | 只查当前笔记本里**已勾选**的文件；取消勾选 = 不用，文件仍在 |
| 流式问答 | SSE 推送，帧类型 `stage` / `sources` / `token` / `done` / `error`；首帧约 0.01s |
| 三条学习路径 | A 理解驱动 / B 应试驱动 / C 日常学习，工作区内可切换 |
| 会话管理 | 重命名、置顶、归档（底部折叠组）、删除；历史消息与「本轮流程」从库里重建 |
| 取消与重新生成 | 取消 = 本轮不留痕；重新生成替换末尾回答，不新增提问 |
| 引用来源 | 回答下方列出本轮检索到的片段与相似度（**不是** compose 实际引用过的内容） |
| 账号与安全 | JWT 双 token + Redis 黑名单、登录失败锁定、限流、trace_id、统一错误 envelope |
| 账号设置 | 改密码（成功后所有旧凭据立即失效）、注销账号（硬删除并级联清理，同名可重注册） |

明确没做：正文内联引用编号、点引用跳 PDF 原文页、闪卡/进度看板/标签体系（已决定不做）、用户自调偏好面板、多 worker 与 Docker 构建验证。

## 架构

```
Vue 3 ──/api──▶ FastAPI ──▶ chat_service ──▶ LangGraph（8 节点）──SSE──▶ 前端
                    │              │
                    │              └── messages 表：历史的唯一来源（不挂 checkpointer）
                    └── pgvector：仅当前笔记本 + 已勾选文件的切片
```

- 8 个节点：`load_context → retrieve → extract_kp → (analyze_gaps | analyze_exam) → select_tools → execute_tools → compose`，工具全部失败时回到 `select_tools` 重试一次。
- 为什么不挂 checkpointer：两存必错（实测重建的历史会被 `add_messages` 再追加一遍，2 条变 6 条）。完整论证见 [ADR-001](docs/adr-001-message-persistence.md)。
- 生成绑定在请求上：客户端断开即取消，整轮问答在流末尾一个事务里写入（取消则一条不写）。

## 技术栈

| 层 | 选型 |
|---|---|
| Web | FastAPI 0.115+ / uvicorn |
| Agent | LangGraph 0.2+（无 checkpointer） |
| 存储 | PostgreSQL 16+ + pgvector；Redis 7 |
| 问答模型 | 任意 OpenAI 兼容端点（默认回落智谱 `glm-4-flash`；本机实测用 opencode zen 的 `deepseek-v4.1-flash`） |
| 向量化 | 智谱 `embedding-3`，2048 维 |
| 前端 | Vue 3 + Vite + Pinia |
| 日志 | structlog（JSON，带 trace_id） |

## 快速开始

### 1. 依赖

- PostgreSQL 16+，装好 `vector` 扩展
- Redis 7
- Python 3.14（本机 venv；`pyproject.toml` 也声明 `>=3.14`）
- Node 20 + pnpm（仅前端）

### 2. 配置

```bash
cp backend/.env.example backend/.env
```

必填：

| 变量 | 用途 |
|---|---|
| `DATABASE_URL` | `postgresql+asyncpg://用户:密码@主机:5432/final_speedrun` |
| `REDIS_URL` | `redis://主机:6379/0` |
| `ZHIPU_API_KEY` | 向量化（embedding-3） |
| `CHAT_BASE_URL` / `CHAT_API_KEY` / `CHAT_MODEL` | 问答端点。留空则回落智谱 OpenAI 兼容端点 + `glm-4-flash` |

若网关要求按会话区分请求头（例如 opencode zen），再配 `CHAT_SESSION_HEADER=x-opencode-session`。

### 3. 建库

- **新库**：首次启动自动 `CREATE EXTENSION vector` + `create_all` 建全部表。
- **已有库 / 升级**：`migrations/` 下的脚本按序手工执行（003 → 010），幂等，可重复跑。**必须先于新代码部署**——新代码的 SELECT/INSERT 直接引用这些列。

### 上传两类文件

- **课件（material）**：切块 + 向量化，参与相似度检索
- **试卷 / 作业（exam）**：按页/整份存原文，**不向量化**，模型在问答时通过 `read_document` 工具按名读取

前端文件面板上传前选「课件」或「试卷 / 作业」；接口字段为 multipart 的 `category`（默认 `material`）。

### 4. 起后端

```bash
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt     # Windows；Linux/macOS 用 .venv/bin/pip

.venv\Scripts\python -m uvicorn main:app --host 127.0.0.1 --port 8000
curl http://127.0.0.1:8000/api/health             # {"status":"healthy"}
```

### 5. 起前端

```bash
cd frontend
pnpm install
pnpm dev          # http://localhost:5173，/api 代理到 8000
```

生产构建：`pnpm build` 产物写到 `backend/frontend/dist`（已 gitignore）。后端设 `SERVE_FRONTEND=true` 时由 FastAPI 同源托管。

### 一键起前后端（不用 IDE）

两个服务就是两个普通进程，和 IDE 无关；IDE 只是帮你敲上面的命令。依赖装过一次之后，任选一种：

**最省事**：直接双击根目录的 `start-dev.cmd`（内部调 `scripts/dev.ps1`，结束时会停住窗口）。

```powershell
# PowerShell（Windows 推荐）：起后端 + 前端，Ctrl+C 一起停
pwsh -File scripts/dev.ps1
```

```bash
# Git Bash / MSYS
bash scripts/dev.sh
```

脚本会等后端健康检查通过再打开 http://localhost:5173；`CHAT_*` 等配置仍从 `backend/.env` 读。

## Docker

```bash
docker compose up -d --build
```

三点必须先知道：

1. `docker-compose.yml` 只透传 `ZHIPU_API_KEY`，**没有** `CHAT_*`，容器里问答会回落到 `glm-4-flash`。
2. 镜像基于 `python:3.11-slim`，本地 venv 是 3.14；两版兼容性**未验证**。
3. 本机没有 Docker，**这个镜像从未真正构建过**；另外它只适用于空数据卷（已有库升级要手工跑迁移）。

## API

统一前缀 `/api`，除注册/登录外都要 `Authorization: Bearer <access_token>`。

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/auth/register` `/auth/login` `/auth/logout` `/auth/refresh` | 注册直接签发 token |
| POST / DELETE | `/auth/password` / `/auth/account` | 改密码（旧密码校验）/ 注销账号（需密码） |
| POST | `/notebooks` | 新建笔记本 |
| GET | `/notebooks` / `/notebooks/{id}` | 列表 / 详情（含文件与切片数） |
| PATCH / DELETE | `/notebooks/{id}` | 重命名 / 删除（级联） |
| POST | `/notebooks/{id}/files` | 上传（multipart，字段名 `file`），返回 `chunk_count` 与 `deduped` |
| PATCH / DELETE | `/notebooks/{id}/files/{fid}` | 启用/停用 / 移除关系 |
| GET | `/notebooks/{id}/files/{fid}/raw` | 取回原文件（原文定位用；inline，归属校验，越界 404） |
| POST | `/notebooks/{id}/chat/stream` | SSE 流式问答 |
| POST | `/notebooks/{id}/chat` | 同一请求体的非流式版本 |
| GET | `/notebooks/{id}/conversations` | 会话列表（置顶优先，最近消息倒序） |
| GET / PATCH / DELETE | `/notebooks/{id}/conversations/{cid}` | 历史消息 / 重命名、置顶、归档 / 删除 |
| GET / PATCH | `/preferences/{user_id}` | 偏好（后端可用，前端无 UI） |
| GET | `/health` | 健康检查 |

SSE 请求体：

```json
{"message": "实验三占总评多少分？", "learning_path": "A", "conversation_id": null, "regenerate": false}
```

帧格式（每帧 `data: <json>`，中文不转义）：

```
{"type":"stage","stage":"retrieve","label":"检索文档","detail":"基于 3 段检索结果"}
{"type":"sources","sources":[{"doc_title":"...","chunk_index":0,"score":0.57,"content":"..."}]}
{"type":"token","text":"..."}
{"type":"done","conversation_id":"uuid","knowledge_points":["..."],"selected_tools":["..."]}
{"type":"error","message":"..."}
```

## 数据模型

```
users ──(username)── notebooks ──< notebook_files >── files ──< chunks
                         │
                         └──< conversations ──< messages
```

- `users.id` 是 UUID，但业务表的 `user_id` 存 username（JWT 的 `sub`），无外键，归属由服务层显式校验。
- `chunks.embedding` 是 `vector(2048)`；检索用 cosine，只 JOIN 当前笔记本且 `is_enabled` 的文件。
- `messages` 存 `role/content/sources/stages/selected_tools`；历史按 token 预算截断（默认 6000，至少保留最近 4 条）。
- 删除文件：`notebook_files` 引用归零时才删 `files` 行，`chunks` 由级联带走。

## 测试

后端按依赖分层，默认那条命令**不连 PG/Redis**：

```bash
cd backend
.venv\Scripts\python -m pytest -q                          # 默认：188 passed，约 6s，不碰外部服务
.venv\Scripts\python -m pytest -m integration -q          # 46 passed：需要真实 PostgreSQL（部分还要 Redis）
.venv\Scripts\python -m pytest -m "unit or integration" -q  # 全量 234
```

- `unit`：只依赖内存替身 / 纯函数
- `integration`：真库用例；库不可达时自动 skip。默认不收集，避免「skip 也算绿」
- `e2e`：保留标记，留给真进程 + 真 LLM 的用例

```bash
cd frontend && pnpm test     # 33 个文件 / 219 条
cd frontend && pnpm build    # 构建即校验（vue-tsc 类型 + 产物）
```

## 目录结构

```
backend/
├── main.py              # 应用入口、中间件、健康检查、静态托管
├── config.py            # pydantic-settings + 问答客户端装配
├── agent/               # LangGraph：graph.py 拓扑、nodes.py 8 节点、events.py 帧、state.py
├── api/                 # auth / notebooks / files / chat / preferences
├── services/            # chat_service（流式、落库、取消语义）、notebook/file/document
├── storage/             # models.py、database.py、redis_client.py
├── parsers/             # pdf_parser、docx_parser、embedding、ingestion
├── tools/               # learning_tools：5 个 @tool
├── preferences/         # 规则匹配 + LLM 提取（LLM 分支当前未接通）
├── middleware/          # trace_id、限流、统一异常
├── auth/                # JWT、密码哈希、黑名单
├── migrations/          # 001–006，手工执行、幂等
└── tests/               # pytest
frontend/src/            # Vue 3：views / components / stores / api / lib
docs/                    # ROADMAP、ADR、验收记录、基线
```

## 已知限制

1. **回答的证据链**：compose 只读工具输出，读不到检索原文。实测两次「材料里有却说没有」，见 [e2e-baseline](docs/e2e-baseline.md)。
2. **首 token 33–75 秒**：首字前有 3–4 段串行 LLM 调用（A/B 路径更慢），且长 prompt 会显著抬高网关 TTFT。
3. **检索粒度**：按字符切块，短文档整篇只有 1 个 chunk，「命中 1 段」约等于整篇。
4. **原文定位只有地基**：sources 已带 `file_id`/`page_number`，`openPdfAt` 与取文件接口可用，但**界面上还没有入口**——等 agent 引用语义定稿后接角标。
4. **偏好学习**：LLM 提取分支要求 `recent_history`，但调用方从未传，实际只有关键词规则在工作。
5. **生成绑定请求**：无 job 队列，关页面即取消；后台生成与完成通知未做。
6. **未验证**：Docker 构建、大文件 PDF 解析质量。
7. **升级会让旧会话失效**：账号级失效依赖 token 里的 `iat`；升级前签发的 token 没有它，无法证明晚于改密时刻，一律按失效处理，需要重新登录一次。

## 文档

- [docs/ROADMAP.md](docs/ROADMAP.md) —— 唯一待办台账（已完成 / 押后理由 / 已知债务 / 决策记录）
- [docs/adr-001-message-persistence.md](docs/adr-001-message-persistence.md) —— 为什么不用 checkpointer
- [docs/e2e-baseline.md](docs/e2e-baseline.md) —— 首次真实链路基线（2026-11-19）
- [docs/verification-notebooks.md](docs/verification-notebooks.md) / [docs/verification-streaming.md](docs/verification-streaming.md) —— 历史验收记录

## License

MIT
