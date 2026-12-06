# Final Speedrun

上传自己的课件与试卷，**优先依据材料**回答、结论可核验的学习助手。单仓应用：FastAPI + LangGraph + PostgreSQL/pgvector + Vue 3，前后端同源部署。

> 当前能力、测试数字与未完成项见 **[docs/STATUS.md](docs/STATUS.md)**（唯一事实源）。历史过程见 [docs/ROADMAP.md](docs/ROADMAP.md)。

## 功能

| 能力 | 说明 |
|---|---|
| 资料入库 | 课件：PDF/DOCX → 切块（800/100）→ 智谱 embedding-3（2048 维）→ pgvector；试卷/作业：PDF 按页、DOCX 整份，**不向量化** |
| 笔记本 | 资料归属笔记本；同一内容按「用户 + 内容 + 用途」去重 |
| 检索 | 只查当前笔记本、已勾选、有向量的片段；预检索 5 段并编号，正文引用 `[n]` 可点回原文页；越界编号标红且不跳转 |
| 流式问答 | SSE；帧类型 `stage` / `sources` / `token` / `tool_call` / `tool_result` / `done` / `error`；每帧带 `seq` |
| 生成循环 | 图上显式「生成 ↔ 工具」：模型可补搜（最多 2 次）或调用讲解/类比/对比/考点工具 |
| 试卷读取 | 模型按文件名与页码调 `read_document`，单次上限 12000 字 |
| 三条学习路径 | A 深度理解 / B 考试专注 / C 日常解释；**目前只影响回答结构** |
| 终态 | 成功、失败、已中断都落库；失败/中断可重试，重新生成失败保留旧回答 |
| 会话管理 | 重命名、置顶、归档、删除；历史消息与「本轮流程」从库里重建 |
| 账号与安全 | JWT 双 token + Redis 黑名单、登录失败锁定、限流、trace_id、统一错误 envelope |

明确没做：出题/讲解视频的产物管线、Docker/CI 实跑、18 次统计与引用准确率、证据字符预算、本地化形态、多租户。

## 架构

```
Vue 3 ──/api──▶ FastAPI ──▶ 回合执行器 ──▶ LangGraph──SSE──▶ 前端
                    │              │
                    │              └── messages：历史的唯一来源（不挂 checkpointer）
                    └── pgvector：仅当前笔记本 + 已勾选 + 有向量的片段
```

- 图：`load_context → retrieve → compose`；`compose` 要工具时走条件边到 `tools`，执行完回 `compose`，不要工具才结束。
- 写库由回合执行器保证：成功/失败/已中断各一次，取消由独立任务补写；不挂 checkpointer（ADR-001）。
- 历史原因见 git 提交与 `docs/简历故事.md`。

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
- **已有库 / 升级**：`migrations/` 下脚本按序手工执行（003 → 012）。005–010 是历史列增量；**011 是破坏性的合表步骤**：DROP 领域表（保留 users），执行前必须备份，执行后不要重跑 006/007/008（它们按已删除的 conversations 结构写）；**012** 建偏好两表并删掉空的 `user_preferences`。新库不需要迁移，启动时 `create_all` 直接建新形状。顺序与告警见 `migrations/README.md`。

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

## 本地一键启动（不装 PostgreSQL / Redis）

给别人用、或者只是想先跑起来看看，用这个。只用 SQLite + 进程内缓存，一个进程、一个端口。

```bash
python scripts/local.py            # 或双击根目录的 start-local.cmd
```

第一次运行会自己做完这些：建虚拟环境、装依赖、生成 `backend/.env`、构建前端。
起来之后浏览器会自动打开 <http://127.0.0.1:8000>。

**模型 key 不用配在文件里。** 启动后点右上角头像 →「模型设置」，填两组：

| 分组 | 填什么 | 缺了会怎样 |
|---|---|---|
| 大模型 | 接口地址 / 模型名 / API Key | 问不了问题 |
| 向量化 | 智谱 API Key | 课件传上去也检索不到 |

两组都是打**不同的服务**，所以分开填；只填一半时界面顶部会一直提示。
填完存进数据库（`app_settings` 表），下次启动自动生效。

常用参数：

```bash
python scripts/local.py --port 9000          # 换端口
python scripts/local.py --no-browser         # 不自动开浏览器
python scripts/local.py --rebuild-frontend   # 强制重新构建前端
```

不想用这个脚本也可以完全手搓，见下面「快速开始」。

编辑代码要热更新的话仍用 `start-dev.cmd`（Vite + uvicorn 两个进程）。

### 一键起前后端（开发用，两个进程）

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

**Ctrl+C 之后要等一下才退出，这是正常的**：后端会先把没跑完的出题任务取消掉、给每张卡写一个终态（最多等 10 秒），再关数据库；`scripts/dev.ps1` 会等它 15 秒，超时才强制结束。在 IDE 里直接右键运行 `backend/main.py` 拿不到这层脚本级宽限期，IDE 的停止按钮可能直接把进程掐断，卡片会停在 `running` 等下次启动按租约回收。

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
| POST | `/notebooks/{id}/files` | 上传（multipart：`file` + `category=material|exam`），返回 `chunk_count` 与 `deduped` |
| PATCH / DELETE | `/notebooks/{id}/files/{fid}` | 启用/停用 / 移除关系 |
| GET | `/notebooks/{id}/files/{fid}/raw` | 取回原文件（原文定位用；inline，归属校验，越界 404） |
| POST | `/notebooks/{id}/chat/stream` | SSE 流式问答 |
| POST | `/notebooks/{id}/chat` | 同一请求体的非流式版本 |
| GET | `/notebooks/{id}/conversations` | 会话列表（置顶优先，最近消息倒序） |
| GET / PATCH / DELETE | `/notebooks/{id}/conversations/{cid}` | 历史消息 / 重命名、置顶、归档 / 删除 |
| GET | `/health` | 健康检查 |

SSE 请求体：

```json
{"message": "实验三占总评多少分？", "learning_path": "A", "conversation_id": null, "regenerate": false}
```

帧格式（每帧 `data: <json>`，中文不转义；`seq` 从 1 稠密递增）：

```
{"type":"stage","stage":"retrieve","label":"检索文档","detail":"基于 5 段原文","seq":2}
{"type":"sources","sources":[{"number":1,"doc_title":"...","page_number":3,"score":0.57,"content":"..."}],"seq":3}
{"type":"tool_call","name":"search_evidence","arguments":{"query":"..."},"seq":4}
{"type":"tool_result","name":"search_evidence","ok":true,"detail":"新增 2 段","seq":5}
{"type":"token","text":"...","seq":6}
{"type":"done","conversation_id":"uuid","knowledge_points":[],"selected_tools":[],"seq":9,"last_seq":9}
{"type":"error","message":"生成失败：上游响应超时，请稍后重试","code":"upstream_timeout","seq":9}
```

## 数据模型

```
users ──(username)── notebooks ──< notebook_files >── files ──< chunks
                         │
                         └──< conversations ──< messages
```

- `users.id` 是 UUID，但业务表的 `user_id` 存 username（JWT 的 `sub`），无外键，归属由服务层显式校验。
- `chunks.embedding` 是 `vector(2048)`；检索用 cosine，只 JOIN 当前笔记本且 `is_enabled` 的文件。
- `files` 有 `category`（material/exam）；`chunks.embedding` 对试卷为 NULL，检索只查非 NULL。
- `messages` 存 `role/content/sources/stages/selected_tools/status/error_code`；历史按 token 预算截断（默认 6000，至少保留最近 4 条）。
- `generation_runs` 每轮一行终态记录（completed/failed/interrupted），不预写 running。
- 删除文件：`notebook_files` 引用归零时才删 `files` 行，`chunks` 由级联带走。

## 测试

后端按依赖分层，默认那条命令**不连 PG/Redis**：

```bash
cd backend
.venv\Scripts\python -m pytest -q                          # 默认：271 passed，约 7s，不碰外部服务
.venv\Scripts\python -m pytest -m integration -q          # 85 passed：需要真实 PostgreSQL（部分还要 Redis）
.venv\Scripts\python -m pytest -m "unit or integration" -q  # 全量 356
```

- `unit`：只依赖内存替身 / 纯函数
- `integration`：真库用例；库不可达时自动 skip。默认不收集，避免「skip 也算绿」
- `e2e`：保留标记，留给真进程 + 真 LLM 的用例

```bash
cd frontend && pnpm test     # 34 个文件 / 259 条
cd frontend && pnpm build    # 构建即校验（vue-tsc 类型 + 产物）
```

## 目录结构

```
backend/
├── main.py              # 应用入口、中间件、健康检查、静态托管
├── config.py            # pydantic-settings + 问答客户端装配 + 超时
├── domain.py            # 状态/文件类别词表（存储、执行器、接口共用）
├── time_text.py         # 时间序列化的唯一出口
├── modules/             # 按业务域纵切，每域自带三层
│   ├── chat/            #   api.py / service.py / repository.py
│   ├── quiz/            #   出题、判卷、试题集、选点、后台调度
│   ├── files/           #   课件入库、知识点、题目证据、检索端口
│   ├── exam/            #   试卷切题与闭集分类
│   ├── notebook/        #   笔记本与「笔记本 ↔ 文件」
│   ├── auth/            #   JWT、密码哈希、本地免登录闸门
│   ├── settings/        #   运行时模型配置（表 app_settings）
│   └── runtime/         #   前端读「当前是什么形态」
├── agent/               # graph.py 拓扑、nodes.py 生成/工具节点、runner.py 执行器、events.py 帧、failures.py 分类
├── storage/             # 引擎、ORM 模型、方言适配、向量库、共享 SQL 片段
├── parsers/             # pdf_parser、docx_parser、embedding、ingestion（课件切块 / 试卷按页）
├── tools/               # learning_tools：5 个 @tool（聊天只用 4 个加工 + 检索/读取）
├── preferences/         # 后台复盘：整份 Markdown + 每本游标
├── middleware/          # trace_id、限流、统一异常
├── migrations/          # 001–033，详见 migrations/README.md
└── tests/               # pytest（默认 unit，-m integration 真库）
frontend/src/            # Vue 3：views / components / stores / api / lib
docs/                    # STATUS、ROADMAP、ADR、审计与交接
```

### 模块边界（两条，都由测试硬拦）

`modules/` 是**按业务域纵切**，不是按层横切；一个域自带 `api` / `service` / `repository` 三层。

| 边界 | 规则 | 由什么拦住 |
|---|---|---|
| 依赖方向 | 跨模块只能依赖对方的 **service**，不许 import 对方的 repository | `tests/test_module_boundaries.py`（台账只许减，现为空） |
| 数据归属 | 一张表的**写**只能来自拥有它的模块 | `tests/test_table_ownership.py`（同上） |

**只卡写、不卡读**：读多表是常态（列表页的一列可能来自三张表），硬拆成多次 service 调用
只会换来 N+1 和破碎的事务边界。写入不同——两个模块都能改同一张表，这条数据就没有主人。

## 已知限制

1. **产物管线未做**：题目集与视频只有设计；聊天里没有出题工具，也没有产物表。
2. **试卷 DOCX 无页码**：只能整份读取；PDF 才能按页。
3. **模式差异有限**：A/B/C 目前只改回答结构，检索与工具相同。
4. **本地化未做**：仍依赖 PostgreSQL + Redis；端口已留，SQLite/内存适配器未写。
5. **统计未固化**：首字与通过率只来自一次 6 用例复跑，尚未跑 18 次 P50/P90 与引用准确率。
6. **未验证**：Docker 构建、CI、大文件 PDF 解析质量。
7. **升级会让旧会话失效**：账号级失效依赖 token 里的 `iat`，升级前的 token 需要重新登录。

## 文档

- [docs/STATUS.md](docs/STATUS.md) —— **当前事实**：能力、数字、未完成
- [docs/PRODUCT.md](docs/PRODUCT.md) —— 产品定义：定位、证据等级、三模式、不做清单
- [CONTEXT.md](CONTEXT.md) —— 术语表（资料、证据、产物、偏好）
- [docs/ROADMAP.md](docs/ROADMAP.md) —— 唯一待办台账与当前路线
- [docs/简历故事.md](docs/简历故事.md) —— 项目故事与面试口径
- [docs/prototype/harness-v1.html](docs/prototype/harness-v1.html) —— 界面静态原型（假数据，不接后端）

## License

MIT
