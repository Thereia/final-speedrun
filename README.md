# Course Learning Agent

**多路径智能学习系统** - 基于 LangGraph + FastAPI + PostgreSQL 的生产级 Agent 项目

---

## 项目特色

### Agent 编排
- **LangGraph 状态机**：三条学习路径（理解驱动/应试驱动/日常学习），动态工具调度与条件回溯
- **偏好学习**：规则匹配 + LLM 提取，跨会话持久化用户学习习惯

### Python 后端
- **异步架构**：FastAPI + asyncpg + SQLAlchemy 2.0 异步 ORM
- **PostgreSQL + pgvector**：向量语义检索（智谱 embedding-3，2048 维）
- **Redis**：缓存热点查询 + 会话状态存储
- **结构化日志**：structlog JSON 日志

### 文档处理
- **解析**：PyMuPDF（PDF）+ python-docx（DOCX）
- **智能切片**：段落边界优先，重叠保留上下文

---

## 技术栈

| 组件 | 技术 |
|------|------|
| **Web 框架** | FastAPI 0.115+ |
| **数据库** | PostgreSQL 16 + pgvector |
| **向量检索** | pgvector (cosine similarity) |
| **缓存** | Redis 7 |
| **Agent 框架** | LangGraph 0.2+ |
| **LLM** | 智谱 GLM-4 + embedding-3 |
| **文档解析** | PyMuPDF + python-docx |
| **日志** | structlog |
| **部署** | Docker + docker-compose |

---

## 快速开始

### 1. 环境准备

```bash
# 克隆仓库
cd course-learning-agent

# 配置环境变量
cp backend/.env.example backend/.env
# 编辑 .env，填入智谱 API Key
```

### 2. Docker 启动（推荐）

```bash
# 启动全部服务（PostgreSQL + Redis + API）
docker-compose up -d

# 查看日志
docker-compose logs -f api

# 停止服务
docker-compose down
```

访问 http://localhost:8000/docs 查看 API 文档。

### 3. 本地开发

```bash
cd backend

# 安装依赖
pip install -r requirements.txt

# 手动启动 PostgreSQL + Redis（或用 Docker）
docker-compose up -d postgres redis

# 初始化数据库（创建表 + pgvector 扩展）
# 启动 API 时会自动执行

# 启动开发服务器
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

---

## API 接口

### 文档上传
```bash
POST /documents/upload
Content-Type: multipart/form-data

# 示例（curl）
curl -X POST http://localhost:8000/documents/upload \
  -F "file=@数据库系统原理.pdf" \
  -F "user_id=user123" \
  -F "category=课件"
```

### 对话查询
```bash
POST /chat/
Content-Type: application/json

{
  "user_id": "user123",
  "message": "什么是 B+ 树索引？",
  "learning_path": "A"  # A: 理解驱动 / B: 应试驱动 / C: 日常学习
}
```

### 偏好管理
```bash
# 获取偏好
GET /preferences/{user_id}

# 更新偏好
PATCH /preferences/{user_id}
{
  "output_format": "一两行背景引入+公式+适用场景",
  "depth": "detailed"
}
```

---

## 三条学习路径

### 路径 A：理解驱动
**目标**：深度理解，解决"看不懂"

**流程**：
1. 识别理解障碍（过于抽象/容易混淆/缺少例子）
2. 选择工具（类比生成/对比表格/深入讲解）
3. 科普式补充

**适用场景**：首次学习新概念、复习模糊知识点

---

### 路径 B：应试驱动
**目标**：考点冲刺，解决"考不好"

**流程**：
1. 分析历年试卷，提取高频考点
2. 按重要程度排序
3. 针对性讲解 + 易混淆点对比

**适用场景**：考前两周突击、刷题阶段

---

### 路径 C：日常学习
**目标**：知识巩固，解决"学得慢"

**流程**：
1. 课件讲解（逐层展开中间结果）
2. 生成练习题
3. 批改反馈 + 薄弱点追加

**适用场景**：跟课进度、作业辅导

---

## 项目结构

```
course-learning-agent/
├── backend/
│   ├── main.py                 # FastAPI 应用入口
│   ├── config.py               # 配置管理
│   ├── requirements.txt        # Python 依赖
│   ├── agent/                  # LangGraph 状态机
│   │   ├── state.py            # Agent 状态定义
│   │   ├── nodes.py            # 状态机节点函数
│   │   └── graph.py            # LangGraph 编译图
│   ├── api/                    # FastAPI 路由
│   │   ├── documents.py        # 文档上传/检索
│   │   ├── chat.py             # 对话接口
│   │   └── preferences.py      # 偏好管理
│   ├── tools/                  # Agent 工具层
│   │   └── learning_tools.py   # 5 个核心工具
│   ├── parsers/                # 文档解析
│   │   ├── base.py             # 解析基类
│   │   ├── pdf_parser.py       # PDF 解析
│   │   ├── docx_parser.py      # DOCX 解析
│   │   ├── embedding.py        # 智谱 embedding-3
│   │   └── ingestion.py        # 入库服务
│   ├── preferences/            # 偏好学习
│   │   ├── schemas.py          # 数据模型
│   │   ├── manager.py          # CRUD
│   │   └── learner.py          # 规则匹配 + LLM 提取
│   └── storage/                # 存储层
│       ├── models.py           # 数据库模型
│       ├── database.py         # 异步引擎 + 会话管理
│       └── redis_client.py     # Redis 客户端
├── docker-compose.yml          # 服务编排
└── README.md
```

---

## 偏好学习机制

### 规则匹配（高频场景，零 LLM 消耗）
- "换个例子" → 提升 `example_quality_threshold`
- "再详细点" → 调整 `depth` 为 `deep`
- "简单点" → 调整 `depth` 为 `brief`

### LLM 提取（复杂意图，仅在规则未命中时调用）
- 从最近 5 轮对话中提取偏好变化
- 结构化输出（`output_format` / `depth`）

---

## 核心工具

| 工具 | 功能 | 路径 |
|------|------|------|
| **analogy_generator** | 生成通俗类比 | A, C |
| **comparison_generator** | 生成对比表格 | A |
| **knowledge_explainer** | 深入讲解知识点 | A, B, C |
| **exam_point_analyzer** | 分析高频考点 | B |
| **quiz_generator** | 生成练习题 | C |

---

## 监控与日志

### 结构化日志
```bash
# 查看实时日志
docker-compose logs -f api

# 日志示例
{"event": "document_ingested", "document_id": "...", "chunks": 42, "timestamp": "2024-11-15T10:30:00"}
{"event": "preference_rule_matched", "text": "换个例子", "timestamp": "2024-11-15T10:31:00"}
```

### Prometheus 指标（可选）
- 访问 http://localhost:9090 查看 Prometheus

---

## 数据库 Schema

### documents（文档表）
- `id` (UUID)
- `user_id` (String)
- `title` (String)
- `doc_type` (pdf/docx)
- `file_path` (String)
- `category` (课件/试卷/作业)

### document_chunks（切片表）
- `id` (UUID)
- `document_id` (UUID)
- `content` (Text)
- `embedding` (Vector(2048))  ← pgvector
- `chunk_index` (Integer)

### user_preferences（偏好表）
- `user_id` (String, PK)
- `output_format` (String)
- `depth` (brief/detailed/deep)
- `example_quality_threshold` (Integer 0-100)

---

## 开发路线图

- [x] 基础架构（PostgreSQL + Redis + FastAPI）
- [x] 文档解析与入库
- [x] 偏好学习模块
- [x] LangGraph 三路径状态机
- [x] 核心工具层
- [x] API 路由
- [ ] 前端界面（Vue 3）
- [ ] 可视化工具（archify 集成）
- [ ] 单元测试
- [ ] 性能优化

---

## 常见问题

**Q: 为什么选 PostgreSQL 而不是 SQLite？**  
A: 生产级项目需要连接池、异步并发和向量检索性能，PostgreSQL + pgvector 是主流方案。

**Q: 能否支持其他 LLM？**  
A: 可以，修改 `config.py` 和相关调用处即可切换（如 OpenAI/DeepSeek）。

**Q: 如何扩展新工具？**  
A: 在 `tools/learning_tools.py` 中用 `@tool` 装饰器定义新函数，加入 `ALL_TOOLS` 列表。

---

## License

MIT
