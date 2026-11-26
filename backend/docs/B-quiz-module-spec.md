# B 阶段：题目集完整功能实现规范

**目标**：用户可以生成、做题、查看做题历史的完整闭环

**状态**：设计已定，待实现

> **注意**：本文档对应 016 之前的模型（`material_quiz` / `past_exam_quiz` 两张题库表）。当前模型见 `docs/quiz-set-design.md`。

---

## 1. 表结构改造

### 1.1 现有表改造

#### material_quiz 与 past_exam_quiz
两表新增字段：
```sql
ALTER TABLE material_quiz ADD COLUMN difficulty VARCHAR(10) 
  CHECK (difficulty IN ('easy', 'medium', 'hard'));

ALTER TABLE past_exam_quiz ADD COLUMN difficulty VARCHAR(10) 
  CHECK (difficulty IN ('easy', 'medium', 'hard'));
```

**说明**：
- `difficulty` 在题目生成时填充（见 1.3）
- 允许 NULL（已有题目暂不标注，下次补）

---

### 1.2 新表：user_quiz_history

```sql
CREATE TABLE user_quiz_history (
  id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
  
  -- 外键：支持两种题目类型（恰好一个非空）
  material_quiz_id UUID REFERENCES material_quiz(id) ON DELETE CASCADE,
  past_exam_quiz_id UUID REFERENCES past_exam_quiz(id) ON DELETE CASCADE,
  CHECK (num_nonnull(material_quiz_id, past_exam_quiz_id) = 1),
  
  user_id VARCHAR(255) NOT NULL,
  notebook_id UUID NOT NULL REFERENCES notebook(id) ON DELETE CASCADE,
  
  -- 答题内容
  user_answer TEXT NOT NULL,          -- 用户当时提交的答案
  correct_answer TEXT NOT NULL,       -- 题目的标准答案
  
  -- 结果
  is_correct BOOLEAN NOT NULL,
  
  -- 时间数据
  time_spent_seconds INT NOT NULL,    -- 用户花费的秒数
  attempt_number INT NOT NULL,        -- 第几次做（1 / 2 / 3...）
  created_at TIMESTAMP DEFAULT NOW(),
  
  -- 复合主键：防止同一用户同一题的同一次尝试重复提交
  UNIQUE (user_id, material_quiz_id, past_exam_quiz_id, attempt_number),
  
  -- 索引
  INDEX idx_user_id (user_id),
  INDEX idx_material_quiz_id (material_quiz_id),
  INDEX idx_past_exam_quiz_id (past_exam_quiz_id),
  INDEX idx_created_at (created_at)
);

-- 在 quiz 表上加索引（用于按难度过滤）
CREATE INDEX idx_material_quiz_difficulty ON material_quiz(difficulty);
CREATE INDEX idx_past_exam_quiz_difficulty ON past_exam_quiz(difficulty);
```

**说明**：
- `material_quiz_id` 和 `past_exam_quiz_id` 恰好一个非空，另一个为 NULL
- `notebook_id` 冗余但保留：用于权限校验和查询优化
- 删除了错误的 `idx_difficulty`

**说明**：
- `attempt_number = 1` 表示第一次做，`= 2` 表示用户做过一次，现在重做
- 允许同一用户做同一题多次（但每次 `attempt_number` 递增）
- `created_at` 用于"最近做题历史"排序

---

## 2. API 接口定义

### 2.1 提交答案

**端点**：`POST /notebooks/{notebook_id}/quizzes/{quiz_id}/submit`

**请求**：
```json
{
  "user_answer": "用户的答案文本（可以是填空、选择或简答）",
  "time_spent_seconds": 120
}
```

**响应（200 OK）**：
```json
{
  "is_correct": true,
  "correct_answer": "标准答案文本",
  "explanation": "为什么这样... （可选，取决于题目配置）",
  "user_answer": "用户提交的答案",
  "quiz": {
    "id": "quiz-uuid",
    "type": "material_quiz",        // 或 "past_exam_quiz"
    "question": "问题文本",
    "difficulty": "medium",
    "options": ["选项A", "选项B", "选项C"]  // 仅选择题有此字段
  },
  "attempt_number": 1
}
```

**关键行为**：
- 提交前不显示标准答案（防止用户作弊）
- 提交后立即返回结果
- 记录到 `user_quiz_history` 表
- `quiz.type` 告诉前端这是哪种类型的题（material_quiz / past_exam_quiz）

---

### 2.2 查询做题历史（带统计）

**端点**：`GET /user/quiz-history`

**查询参数**：
- `?group_by=difficulty` — 按难度分组统计（默认）
- `?notebook_id={id}` — 筛选单个笔记本（可选，省略则返回全部）
- `?difficulty=medium` — 筛选特定难度的做题记录（可选）
- `?limit=20&offset=0` — 分页（可选，默认 limit=20）

**响应（200 OK）**：
```json
{
  "summary": {
    "total_attempts": 15,           // 15 条做题记录（包括重复）
    "unique_quizzes": 8,            // 实际不同的 8 道题
    "total_correct": 10,            // 在 15 条记录中，10 条是对的
    "overall_accuracy": 0.667,      // 10/15
    "by_difficulty": {
      "easy": {
        "total_attempts": 5,
        "unique_quizzes": 4,
        "correct": 4,
        "accuracy": 1.0
      },
      "medium": {
        "total_attempts": 7,
        "unique_quizzes": 3,
        "correct": 4,
        "accuracy": 0.571
      },
      "hard": {
        "total_attempts": 3,
        "unique_quizzes": 1,
        "correct": 1,
        "accuracy": 0.333
      }
    }
  },
  "history": [
    {
      "quiz_id": "quiz-uuid-1",
      "type": "material_quiz",
      "question": "数据库中 JOIN 的作用是...",
      "difficulty": "medium",
      "is_correct": true,
      "user_answer": "我的答案",
      "correct_answer": "标准答案",
      "time_spent_seconds": 120,
      "attempt_number": 1,
      "created_at": "2026-11-25T10:00:00Z",
      "notebook_id": "nb-uuid"
    },
    {
      "quiz_id": "quiz-uuid-1",
      "type": "material_quiz",
      "question": "数据库中 JOIN 的作用是...",
      "difficulty": "medium",
      "is_correct": false,
      "user_answer": "我的第二次答案（不同）",
      "correct_answer": "标准答案",
      "time_spent_seconds": 180,
      "attempt_number": 2,
      "created_at": "2026-11-26T14:30:00Z",
      "notebook_id": "nb-uuid"
    }
  ],
  "pagination": {
    "total": 15,
    "limit": 20,
    "offset": 0
  }
}
```

**关键说明**：
- `total_attempts` = 总做题记录数（包括重复），`unique_quizzes` = 不同题目数
- `accuracy` 基于**每题的最后一次尝试**计算（见 5.2 节）
- 返回历史时不做过滤，前端可选择展开或折叠
- `by_difficulty` 中的统计也按"最后一次尝试"计算

---

### 2.3 按难度过滤题目

**端点**：`GET /quizzes?difficulty=medium`

**查询参数**：
- `?difficulty=easy|medium|hard` — 过滤难度
- `?limit=10&offset=0` — 分页

**响应（200 OK）**：
```json
{
  "quizzes": [
    {
      "id": "quiz-uuid",
      "question": "问题文本",
      "difficulty": "medium",
      "quiz_type": "material_quiz",  // 或 past_exam_quiz
      "options": ["A", "B", "C", "D"]  // 选择题才有
    }
  ],
  "pagination": {
    "total": 42,
    "limit": 10,
    "offset": 0
  }
}
```

---

## 3. 题目难度标注流程

### 3.1 现有题库的初始标注

**操作**（一次性）：
1. 导出所有现有的 material_quiz 和 past_exam_quiz
2. 由人工（或批量 LLM 评估）标注 `difficulty`
3. 更新表

**预计工期**：10 分钟（如果题数 < 50）

---

### 3.2 新题生成的难度验证流程

**生成新题时的完整流程**：

```
步骤 1: 用户请求生成题目（指定难度 difficulty=medium）
  ↓
步骤 2: LLM 生成题目（带难度约束）
  Prompt: "生成一个数据库 SQL 查询题，难度为 medium（中等）。
           难度定义：需要 JOIN + WHERE + GROUP BY，耗时 5-10 分钟。
           返回 JSON: { question, options, correct_answer }"
  ↓
步骤 3: GLM-4 二次校验
  Prompt: "评估这道题的难度：
           [生成的题目]
           它是 easy / medium / hard？（给出理由）"
  ↓
步骤 4: 检查评估结果
  if (评估难度 == 要求难度):
    存库，difficulty 字段填 medium
  else:
    返回步骤 2 重试（最多重试 3 次）
    
步骤 5: 异常处理
  if (3 次重试都失败 或 任何步骤 LLM 调用失败):
    返回 HTTP 500 + "题目生成失败，请稍后重试"
    记录具体失败原因进 application 日志（包括第几次失败、GLM-4 返回的错误）
    不落库任何半成品记录
```

**关键代码位置**：
- 步骤 2、3、5 的 LLM 调用 → `backend/services/quiz_generation_service.py`（新文件）
- 重试逻辑、错误日志 → 同上

---

## 4. "我的做题"页面设计

### 4.1 页面位置和访问权限

**位置**：全局用户中心页面（不在笔记本内）

**路由**：`GET /user/quiz-history` → 前端渲染单独页面

**权限检查规则**：
```
1. /user/quiz-history
   - 未登录 → 302 重定向到登录页
   - 已登录 → 只返回当前登录用户的记录
   - 查询参数中的 user_id 被忽略（防止越权查看其他用户数据）
   - 示例：即使传 ?user_id=other，也返回当前用户的记录

2. /notebooks/{notebook_id}/quizzes/{quiz_id}/submit
   - 检查当前用户是否有权访问该笔记本（读权限）
   - 权限不足 → 403 Forbidden
   - 否则允许提交

3. /quizzes?difficulty=medium
   - 如果带 ?notebook_id=X，检查用户对该笔记本的访问权限
   - 权限不足 → 403 Forbidden
   - 如果不带 notebook_id，返回该用户有权访问的所有笔记本里的题目
```

**导航入口**：
- 侧边栏"我的学习" → "做题历史"
- 或顶部用户菜单 → "统计数据"

---

### 4.2 页面布局和展示逻辑

**上半部分（统计卡片）**：
```
┌─────────────────────────────────┐
│ 总共做了 8 道题（15 条记录）      │
│ 答对 10 条 (基于最后一次尝试)    │
│ 总体正确率 67%                   │
├─────────────────────────────────┤
│ 按难度分类（基于最后一次尝试）：  │
│ ☐ Easy    4 道题  4/4   (100%)  │
│ ☐ Medium  3 道题  4/7   (57%)   │
│ ☐ Hard    1 道题  1/3   (33%)   │
└─────────────────────────────────┘
```

**下半部分（做题历史表）**：
```
┌────────┬──────┬────┬──────┬──────────┬────────┐
│ 题目    │ 难度  │对错 │用时  │ 时间     │ 操作   │
├────────┼──────┼────┼──────┼──────────┼────────┤
│ SQL... │ 中等  │ ✓  │ 2m  │ 11-26    │ [再做] │
│        │      │   │     │ 14:30    │        │
│ SQL... │ 中等  │ ✗  │ 3m  │ 11-25    │ [再做] │
│        │      │   │     │ 10:00    │        │
└────────┴──────┴────┴──────┴──────────┴────────┘
```

**展开详情（点击任意行或"查看全部尝试"）**：
```
题目: 数据库中 JOIN 的作用是...
难度: 中等
笔记本: 数据库基础

📋 第 1 次尝试 (2026-11-25 10:00)
   用时: 2 分钟
   我的答案: ...
   结果: ✗ 错误
   
📋 第 2 次尝试 (2026-11-26 14:30)  ← 这个用于统计
   用时: 3 分钟
   我的答案: ...
   结果: ✓ 正确
   
📋 第 3 次尝试 (2026-11-27 09:15)  ← 最新，也用于统计
   用时: 1 分钟 30 秒
   我的答案: ...
   结果: ✓ 正确 ← 此次最新，取它
```

**展示逻辑**：
- 默认**按 created_at DESC 排序**（最新的做题记录优先）
- 默认**只显示每题的最后一次尝试**
- 点击"查看全部尝试（N 次）"展开该题的所有历史
- 统计数字基于所有题的"最后一次尝试"计算（见 5.2 节）

---

### 4.3 筛选和排序

**筛选选项**（前端实现，可选）：
- 按难度：Easy / Medium / Hard / 全部
- 按笔记本：下拉选择
- 按结果：全部 / 仅正确 / 仅错误
- 按日期范围：最近 7 天 / 最近 30 天 / 全部

**排序**（前端实现，可选）：
- 默认"最新做题时间优先"（created_at DESC）
- 可选"正确率从高到低"
- 可选"用时从长到短"

**后端支持的查询参数**：
```
GET /user/quiz-history?notebook_id=X&difficulty=medium&limit=20&offset=0
  - notebook_id: 筛选特定笔记本（可选）
  - difficulty: easy / medium / hard（可选）
  - limit: 分页大小，默认 20，最大 100
  - offset: 分页偏移，默认 0
```

---

## 5. 重复作答规则

### 5.1 重做的基本行为和 attempt_number 管理

**用户重做同一道题时**：

1. **查看历史**：用户可在"我的做题"页面看到之前的所有尝试（按时间列出）
2. **重做流程**：
   - 点击"再做一次" → 进入新的答题界面
   - **不显示**前一次的答案（防止用户偷看）
   - 重新作答 → 提交
3. **attempt_number 自动计算**（后端逻辑）：
   ```python
   def submit_answer(user_id, material_quiz_id, past_exam_quiz_id, user_answer, time_spent_seconds):
       # 步骤 1：查询该用户该题之前做过几次
       # 注意：只有一个 ID 非空，另一个是 NULL
       max_attempt = db.query(user_quiz_history).filter(
           user_id=user_id,
           material_quiz_id=material_quiz_id or NULL,
           past_exam_quiz_id=past_exam_quiz_id or NULL
       ).max(attempt_number) or 0
       
       next_attempt_number = max_attempt + 1
       
       # 步骤 2：检查答案
       correct_answer = get_correct_answer(material_quiz_id or past_exam_quiz_id)
       is_correct = check_answer(user_answer, correct_answer)
       
       # 步骤 3：插入记录（attempt_number 由后端自动算）
       record = UserQuizHistory(
           material_quiz_id=material_quiz_id,
           past_exam_quiz_id=past_exam_quiz_id,
           user_id=user_id,
           user_answer=user_answer,
           correct_answer=correct_answer,
           is_correct=is_correct,
           time_spent_seconds=time_spent_seconds,
           attempt_number=next_attempt_number,  # ← 后端自动算，不由前端传入
           created_at=now()
       )
       db.insert(record)
       
       return {is_correct, attempt_number=next_attempt_number, ...}
   ```

---

### 5.2 统计时的计算规则

**"这道题的正确率"怎么算**？

**规则**：用该用户在该道题上的**最后一次尝试（按 created_at DESC）的结果**

**后端统计 SQL**：
```sql
-- 用户总体正确率：分母是题数，每题只认最后一次尝试
WITH ranked AS (
  SELECT
    h.quiz_id,
    h.is_correct,
    ROW_NUMBER() OVER (
      PARTITION BY h.quiz_id
      ORDER BY h.created_at DESC, h.attempt_number DESC
    ) AS rn
  FROM user_quiz_history h
  JOIN quizzes q ON h.quiz_id = q.id
  JOIN quiz_sets s ON q.set_id = s.id
  WHERE h.user_id = :user_id
)
SELECT
  COUNT(*) FILTER (WHERE rn = 1)                AS unique_quizzes,
  COUNT(*) FILTER (WHERE rn = 1 AND is_correct) AS total_correct,
  COUNT(*)                                      AS total_attempts
FROM ranked;
-- accuracy = total_correct / unique_quizzes，服务层算，0 道时为 0.0
```

**说明**：题库合并成一张 `quizzes` 之后，「这是哪道题」只有 `h.quiz_id` 一个口径，不再 `COALESCE(material_quiz_id, past_exam_quiz_id)`；`created_at` 同刻用 `attempt_number` 兜底，保证「最后一次」是确定的那一条。`unique_quizzes` 是题数、`total_attempts` 是记录数，同一题做 10 次只算 1 道。按难度分组的卡片与整体用同一条 SQL 的 `GROUP BY GROUPING SETS ((), (difficulty))`，筛选条件只拼一次，否则卡片与列表会各说各话。实现见 `backend/services/quiz_submission_service.py`（`GET /api/user/quiz-history`）。

**例**：
- 用户第 1 次做题 X，答错
- 用户第 2 次做题 X，答对
- 统计时："题目 X 答对了" ✓（取的是第 2 次）

**理由**：
- 反映用户的**最终掌握程度**，而不是首次印象
- C² 自适应难度时，以"最后一次"为基准调整下一题难度

---

### 5.3 前端展示

### 5.3 前端展示

**做题历史列表**：
- API 返回**所有尝试**的完整记录（后端不过滤）
- 前端接收到 API 数据后，按 `material_quiz_id` / `past_exam_quiz_id` 分组
- 每组**默认只显示 attempt_number 最高的那条**（即最后一次）
- 下方可点击"查看全部尝试（N 次）"展开该题的所有记录

**展开后的显示顺序**：
- 按 `created_at DESC` 排序（最新的尝试优先）
- 标记哪一次是"最后一次"（用于统计）

**示例**：
```
[已折叠状态] SQL 题 · 中等 · ✓ 正确 · 11-27 09:15
            （点击展开查看 3 次尝试）

[展开状态]
  📋 第 3 次尝试 (2026-11-27 09:15)  ← 最后一次（用于统计）
     结果: ✓ 正确 | 用时: 1m 30s
     我的答案: ...
     [隐藏/显示标准答案]
  
  📋 第 2 次尝试 (2026-11-26 14:30)
     结果: ✓ 正确 | 用时: 3m
     我的答案: ...
     [隐藏/显示标准答案]
  
  📋 第 1 次尝试 (2026-11-25 10:00)
     结果: ✗ 错误 | 用时: 2m
     我的答案: ...
     [隐藏/显示标准答案]
```

---

## 6. 题目生成的异步处理

**现状问题**：每次生成题目会调 2 次 LLM（DeepSeek 生成 + GLM-4 验证），且可能重试 3 次 → 最多 6 次调用 → 很慢

**改为异步背景任务**：

### 6.1 新 API：发起生成任务

**端点**：`POST /notebooks/{notebook_id}/quizzes/generate-job`

**请求**：
```json
{
  "count": 10,
  "difficulty": "medium",
  "quiz_type": "material_quiz"  // 或 "past_exam_quiz"
}
```

**响应**：
```json
{
  "job_id": "job-uuid-123",
  "status": "pending",
  "created_at": "2026-11-25T10:00:00Z"
}
```

---

### 6.2 新 API：查询生成进度

**端点**：`GET /notebooks/{notebook_id}/quizzes/generate-job/{job_id}`

**响应**：
```json
{
  "job_id": "job-uuid-123",
  "status": "in_progress",  // 或 "completed" / "failed"
  "progress": {
    "total": 10,
    "completed": 7,
    "failed": 0
  },
  "quizzes": [
    {
      "id": "quiz-uuid",
      "question": "...",
      "difficulty": "medium",
      "quiz_type": "material_quiz"
    }
  ],
  "created_at": "2026-11-25T10:00:00Z",
  "completed_at": null  // 完成时填充
}
```

---

### 6.3 前端轮询逻辑

```javascript
// 用户点击"生成 10 道 medium 题"
const response = await POST('/notebooks/{id}/quizzes/generate-job', {
  count: 10,
  difficulty: 'medium'
});

const jobId = response.job_id;

// 显示进度条
showProgressDialog(`正在生成题目...`);

// 每 2 秒查询一次
const pollInterval = setInterval(async () => {
  const job = await GET(`/notebooks/{id}/quizzes/generate-job/${jobId}`);
  
  updateProgress(job.progress.completed, job.progress.total);
  
  if (job.status === 'completed') {
    clearInterval(pollInterval);
    showSuccessMessage(`生成完成！${job.quizzes.length} 道题已添加`);
    refreshQuizList();
  } else if (job.status === 'failed') {
    clearInterval(pollInterval);
    showErrorMessage(`生成失败，请查看日志`);
  }
}, 2000);
```

---

### 6.4 后端背景任务实现

```python
# 新表：quiz_generation_job
CREATE TABLE quiz_generation_job (
  id UUID PRIMARY KEY,
  notebook_id UUID NOT NULL FK,
  user_id VARCHAR NOT NULL,
  
  status VARCHAR(20) CHECK (status IN ('pending', 'in_progress', 'completed', 'failed')),
  
  request_body JSON,  -- { count, difficulty, quiz_type }
  total_requested INT,
  total_generated INT,
  total_failed INT,
  
  error_message TEXT,
  created_at TIMESTAMP,
  completed_at TIMESTAMP
);

# 后台 Worker 伪代码
def process_generation_job(job_id):
    job = db.get(quiz_generation_job, job_id)
    job.status = 'in_progress'
    db.save(job)
    
    request = json.loads(job.request_body)
    generated_count = 0
    failed_count = 0
    
    for i in range(request['count']):
        try:
            quiz = generate_quiz_with_verification(
                difficulty=request['difficulty'],
                quiz_type=request['quiz_type'],
                notebook_id=job.notebook_id,
                max_retries=3
            )
            generated_count += 1
        except Exception as e:
            failed_count += 1
            log_error(f"Job {job_id}: Failed to generate quiz {i+1}: {e}")
    
    job.status = 'completed' if failed_count == 0 else 'completed_with_errors'
    job.total_generated = generated_count
    job.total_failed = failed_count
    job.completed_at = now()
    db.save(job)
```

---

## 7. 实现清单

### 后端

#### 数据库迁移
- [ ] 迁移：user_quiz_history 表建立（material_quiz_id / past_exam_quiz_id 二选一）
- [ ] 迁移：material_quiz 和 past_exam_quiz 新增 difficulty 字段
- [ ] 迁移：quiz_generation_job 表建立（异步任务追踪）

#### 核心服务
- [ ] 新文件：`backend/services/quiz_generation_service.py`
  - [ ] LLM 生成题目（with difficulty constraint）
  - [ ] GLM-4 二次校验难度
  - [ ] 重试逻辑（最多 3 次）
  - [ ] 异常处理与日志记录
- [ ] 新文件：`backend/workers/quiz_generation_worker.py`
  - [ ] 后台异步任务处理（使用 Celery 或 APScheduler）
  - [ ] 更新 job 状态

#### API 实现
- [ ] 新 API：`POST /notebooks/{notebook_id}/quizzes/{quiz_id}/submit`
  - [ ] 请求验证
  - [ ] 权限检查
  - [ ] 答案提交 + 记录历史
  - [ ] 返回结果和标准答案
- [ ] 新 API：`GET /user/quiz-history`
  - [ ] 权限检查（只返回当前用户的记录）
  - [ ] 分页、筛选、排序
  - [ ] 统计计算（基于"最后一次尝试"）
  - [ ] 返回所有尝试（前端自行过滤）
- [ ] 新 API：`GET /quizzes?difficulty=medium`
  - [ ] 支持难度过滤
  - [ ] 支持笔记本过滤
  - [ ] 支持分页
- [ ] 新 API：`POST /notebooks/{notebook_id}/quizzes/generate-job`
  - [ ] 创建异步任务
  - [ ] 返回 job_id
- [ ] 新 API：`GET /notebooks/{notebook_id}/quizzes/generate-job/{job_id}`
  - [ ] 查询任务进度
  - [ ] 权限检查

#### 权限与安全
- [ ] 实现权限检查函数 `check_notebook_access(user_id, notebook_id)`
- [ ] 确保 `/user/quiz-history` 忽略 user_id 参数（防止越权）

---

### 前端

#### 页面与组件
- [ ] 新页面：`pages/UserQuizHistory.vue`
  - [ ] 统计卡片（总题数、正确率、按难度分类）
  - [ ] 做题历史表（可折叠查看所有尝试）
  - [ ] 筛选器（难度、笔记本、结果）
- [ ] 新组件：`components/QuizHistoryTable.vue`
  - [ ] 显示做题记录列表
  - [ ] 展开/折叠某题的所有尝试
- [ ] 新组件：`components/QuizGenerationProgress.vue`
  - [ ] 显示题目生成进度对话框
  - [ ] 轮询更新 job 状态

#### 路由与导航
- [ ] 添加路由：`/user/quiz-history`
- [ ] 侧边栏菜单中添加"做题历史"入口
- [ ] 顶部用户菜单中添加"统计数据"入口

#### 现有页面改造
- [ ] 改页面：题目详情页 / 答题页
  - [ ] 提交答案后显示"对/错"结果
  - [ ] 显示标准答案和解释
  - [ ] 添加"再做一次"按钮

---

### 验证

#### 功能验证
- [ ] 表结构可建立（SQL 无语法错误，FK 关系正确）
- [ ] API 返回格式正确（与本规范完全一致）
- [ ] 前端页面能显示（至少 3 个做题记录的测试数据）
- [ ] 重复作答逻辑可工作（同一题做 3 次，历史全部记录）
- [ ] 统计基于"最后一次"计算（验证 attempt_number 递增和统计 SQL）
- [ ] 权限检查生效（非笔记本成员无法访问、无法越权查看他人数据）

#### 异步生成验证
- [ ] 生成任务可正常创建（返回 job_id）
- [ ] 进度查询 API 可正常轮询
- [ ] 题目生成质量检查（难度评估是否准确）
- [ ] 失败恢复（生成失败时返回 500，日志记录明确）

#### 端到端测试
- [ ] 用户做题 → 提交 → 查看历史 → 看到结果 → 再做一次 → 新记录入库 → 统计更新
- [ ] 生成 10 道题 → 轮询进度 → 完成后查看题目列表

---

## 8. 与 C² 的衔接

**C² 自适应难度依赖的数据来自这个阶段**：
- `user_quiz_history` 表（做题历史）
- `difficulty` 字段（题目难度标注）
- `quiz_generation_job` 表（生成历史追踪）

**C² 实现时会**：
- 读用户做题历史 → 计算每个难度的准确率
- 根据准确率动态调整下一题的难度
- 使用后台任务异步生成对应难度的题目

---

**交付时间**：设计已定，可立即实现。
