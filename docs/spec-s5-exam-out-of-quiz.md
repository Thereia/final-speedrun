# S5 施工单：试卷退出出题链路，只做「知识点的参考题」

> 2026-11-28。**不新增迁移**（可能删列，见 §5）。上游：P2 已合并（试卷能切成题、题能标到知识点）。
> 这一单是**简化**：把 P2 的「按题出题」整条废掉，保留「题标到知识点」。

---

## 0. 一句话

**出题只有一条路：知识点 → 课件原文 → 出题。** 试卷切成题之后只挂到知识点上当**参考题**（给人看、给复习用），不参与生成。

### 0.1 目标形态

```
出题：知识点（笔记本级） → 按节分配 → 证据 = 课件块 → 逐题生成
试卷：切题 → 标到知识点（闭集分类） → 知识点的「参考题」，只读
```

### 0.2 为什么这么做（用户裁定）

- 试卷和课件已经是同一套知识点（P1/P2 铺好的），**再分两条出题路只是重复**
- 出题时用户要选"课件自测/试卷自测"是多余的：他想的是"用这些资料考我"
- 真题的价值在「这个知识点以前考过什么」，不在「用真题再生成一道新题」
- 顺带删掉 P2 里最复杂的一段（按题摊点、名额比例分、两路拼 sources）

---

## 1. 要删的东西（出题链路）

| # | 删什么 | 位置 |
|---|---|---|
| 1 | `source` 参数从建卡接口去掉 | `api/quiz_sets.py:78-79`（`Literal["material","past_exam"]`） |
| 2 | `source` 从 `QuizSetService.create` 去掉 | `services/quiz_set_service.py:772` |
| 3 | `SOURCE_LABELS` 只剩一种（或整个删掉） | `quiz_set_service.py:134` |
| 4 | `prepare_quiz_sources` 里的 `if source == "past_exam":` 整段 | `quiz_generation_service.py:1824` 起 |
| 5 | `_prepare_from_questions`（按题摊点）整个方法 | 同名方法 |
| 6 | `_question_share` / `_question_count` / `_questions_by_point` / `_used_exam_questions` | 同上，只服务按题路径 |
| 7 | `_exam_units` / `sample_exam_pages`（按页出题） | 两个方法 |
| 8 | `_SOURCE_CATEGORIES` 里的 exam 项；建卡时的类型校验 | `quiz_generation_service.py:331`、`:495` |
| 9 | worker 里的 `origin` 分支（不再有两种来源） | `quiz_generation_worker.py:390-392` |
| 10 | 前端生成表单里的「来源」选择 | `QuizGenerateDialog.vue` 等 |
| 11 | 前端卡片的「试卷自测」标签、`SourceLabels` | `quiz-set-cards.ts`、`api/quiz-sets.ts` |
| 12 | `duplicate` 里的 `source` 复制 | `quiz_set_service.py` duplicate |

**注意第 8 条**：建卡时的「文件类型必须与 source 一致」校验要跟着变——现在只出课件，所以**勾选里混进试卷文件要被拒**，还是**自动忽略试卷**？见 §4 决策点。

---

## 2. 要保留的东西

| 保留 | 为什么 |
|---|---|
| `exam_questions` 表 | 参考题的载体（题号、题干、答案、页码） |
| `exam_page_extractions` | 切题的断点续跑 |
| `exam_classifications`（双指纹） | 题标到知识点的令牌 |
| `exam_split_service`（视觉切题） | 切题还在做，只是产物不再用于生成 |
| `knowledge_point_evidence.exam_question_id` | **这就是「知识点 → 参考题」那根线** |
| `files.exam_layout` | 界面显示「已按题导入 12 题」/「按页」 |
| `_seed_points_from_material`（只读搬运） | 出题时把笔记本级的点搬进套卡表 |

**关键**：`knowledge_point_evidence` 那张表原本是「点 → 出处（块或题）」。删掉按题出题之后，它变成两个用途：
- `chunk_id` 指向的块 = **出题证据**
- `exam_question_id` 指向的题 = **参考题**（只读）

一条 CHECK 已经保证了二选一。**结构不用改。**

---

## 3. 要新增的东西（很小）

### 3.1 参考题查询

知识点详情要显示"这个点以前考过哪几道真题"。一条 SQL：

```sql
SELECT q.number, q.sub_number, q.stem, q.answer, f.original_filename
  FROM knowledge_point_evidence e
  JOIN exam_questions q ON q.id = e.exam_question_id
  JOIN files f ON f.id = q.file_id
 WHERE e.point_id = :point_id
   AND e.exam_question_id IS NOT NULL
 ORDER BY q.number, q.sub_number
```

### 3.2 接口加字段

`GET /api/notebooks/{id}/files/{file_id}/knowledge-points` 与知识点的任何返回里，每条点加：

```
reference_questions: [{number, sub_number, stem, answer, file_name}]
```

`quiz_set_service._knowledge_points`（详情页那张表）也加，这样做题页能显示"这个点以前考过 → 第 3 题"。

### 3.3 界面

- 知识点 tab 里的 `课件 p12 | 真题 2024 第 3 题(2)` —— **P2 之后就差这个字段**，加上就成立
- 文件详情里试卷那一栏保留「已按题导入 12 题」

---

## 4. 三个决策（用户已拍板）

### 决策一：`source` 参数**删掉**，但收到要留痕

用户原话：「删，别让旧的参数影响决策」。

```python
# CreateQuizSetRequest 里删掉 source 字段
# 删后：source 不再参与任何决策（这次用什么资料，只看 notebook_id + file_ids）
```

**但"删字段"不等于"静默"**：Pydantic 默认 `extra="ignore"`，老客户端传 `source="past_exam"` 会被悄悄丢掉。所以要加一条**可观测**：

```python
# 建卡入口：如果请求体里出现了 source，记一条 warning
logger.warning("quiz_set_source_ignored", value=..., set_id=...)
```

理由：决策不受它影响（用户的要求），但日志里查得到"有老客户端还在传"。没有这条，将来排查「为什么试卷卡变成了课件卡」会毫无线索。

**`quiz_sets.source` 列不动**：老卡有值，删了历史页会错。新卡一律写 `'material'`。

### 决策二：`quizzes.exam_question_id` / `source_question_label` **删列**

用户原话：「如果他们不是题库的话，就删了吧。我们出题只用题库里的真题作为参考，不直接写真题」。

```
quizzes 行 = 我们**生成**的题，不是题库
题库 = exam_questions（真题）
生成的题不该反向指向真题 → 两列删掉
```

迁移 029 两句 `DROP COLUMN`。**同时删**这三处引用：

| 位置 | 删什么 |
|---|---|
| `_save_quiz` 的 INSERT（`:2662-2666`） | 列清单里那两列 |
| `_quiz_item`（`quiz_set_service.py:1150-1174`） | 返回值里的 `source_question_label` |
| `duplicate`（`:1000-1023`） | 复制时抄那两列 |

**代价**：`test_p2_quiz_from_questions.py` 整个文件、`test_p2_defects.py` 的 ②③④ 本来就要删，净成本低。
**前端**：`QuizSetQuiz` 里的 `exam_question_id` / `source_question_label` 一起删，引用展示改回「页码/章节」。

### 决策三：前端不呈现，后端只做兜底校验

用户原话：「我们干脆别在页面里呈现试卷文件不就行了吗」。

```
出题弹框的「来源」只列 category='material' 的文件
→ 用户根本勾不到试卷
```

后端仍保留一条校验（防老前端、防直接调接口）：

```
file_ids 里含 category='exam' → 400「试卷不能作为出题来源」
```

**但它不再是"用户会撞到的场景"，只是非法请求**，验收挂在"建卡校验"那批里，不单独立决策点。

---

## 5. 迁移（如果要删列）

`029_drop_exam_quiz_columns.py`：

```sql
ALTER TABLE quizzes DROP COLUMN IF EXISTS exam_question_id;
ALTER TABLE quizzes DROP COLUMN IF EXISTS source_question_label;
```

**不删** `notebook_knowledge_points` / `knowledge_point_evidence` / `exam_questions` / `exam_page_extractions` / `exam_classifications`。

`quiz_sets.source` 列：**保留**（老卡有值，删了历史页会错）。新卡一律写 `'material'`。

`models.py` 同步删两个字段。

---

## 6. 要改的测试

P2 的验收里，**按题出题相关的一批要删**（不是改，删）：

- `test_p2_quiz_from_questions.py` 整个文件（或只留「分类结果能被知识点查到」那几条）
- `test_p2_defects.py` 里 ②③④ 相关（按题 0 道回退、选点过滤、试卷卡文案）
- `test_p2_exam_classify.py` **保留**（分类还活着）
- `test_p2_exam_split.py` / `test_p2_exam_bank_db.py` **保留**（切题还活着）
- `test_p2_vision.py` **保留**

`test_quiz_q1_acceptance.py` 的 E1/E2（试卷按页出题）**要删**——那条路径不存在了。

---

## 7. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 建卡不带 source | 成功，`quiz_sets.source='material'` |
| 2 | 建卡带 `source="past_exam"` | **400**，文案说明试卷已并入题库 |
| 3 | 勾选里含试卷文件 | **400**「试卷不能作为出题来源」 |
| 4 | 课件出题 | 5 道题、`exam_question_id` 不存在、引用是页码/章节 |
| 5 | 知识点带参考题 | 详情接口的每条点有 `reference_questions`，含题号与题干 |
| 6 | 参考题不影响出题 | 同一份课件，加不加试卷，出题的证据都只来自课件块 |
| 7 | 试卷仍能切题 | `exam_layout='by_question'`、题数 > 0（切题链路没坏） |
| 8 | 试卷仍能标点 | `exam_classifications` 有行、`knowledge_point_evidence` 有 `exam_question_id` 非空的行 |
| 9 | 迁移幂等 | 029 连跑两次无报错 |
| 10 | 不回归 | 课件按节出题（A6）行为不变；全量测试全绿 |

---

## 8. 风险

| 风险 | 处置 |
|---|---|
| 老卡（`source='past_exam'`）打不开 | 只删出题入口，不删数据；详情页照旧能读。验收 #2 顺带验 |
| 删列的迁移关联 P2 测试 | 先删测试里的引用，再删列，否则 `create_all` 与迁移不一致 |
| 用户以为了「试卷不能出题」= 试卷没用了 | 界面要明说：试卷的价值是"知识点的参考题"，在知识点 tab 里看得到 |

---

## 9. 明确不做

- 不改切题（视觉）链路
- 不改分类（闭集）链路
- 不删 `exam_questions` 等五张表
- 不合并"两条路"——**是把两条路删成一条**，不是合并
