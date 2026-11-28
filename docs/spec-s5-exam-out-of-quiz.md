# S5 施工单：试卷退出出题链路，只做「知识点的参考题」（v2）

> 2026-11-28。迁移 **029**（删两列）。上游：P2 已合并。
> v2 按评审重写：补「谁触发切题/分类」、修正参考题 SQL 的错误 id、重写测试影响面与验收。

---

## 0. 一句话

**出题只有一条路：知识点 → 课件原文 → 出题。** 试卷切成题之后只挂到知识点上当**参考题**（只读），不参与生成。

### 0.1 目标形态

```
出题：知识点（笔记本级） → 按节分配 → 证据 = 课件块 → 逐题生成
试卷：切题 → 标到知识点 → 知识点的「参考题」，只读
```

### 0.2 为什么这么做（用户裁定）

- 试卷和课件已经是同一套知识点，**再分两条出题路只是重复**
- 出题时让用户选「课件自测 / 试卷自测」是多余的
- 真题的价值在「这个知识点以前考过什么」，不在「用真题再生成一道新题」
- 顺带删掉 P2 最复杂的一段（按题摊点、名额比例分、两路拼 sources）

---

## 1. 关键前提：切题与分类的新触发点（v2 新增，评审指出会坏）

**P2 里切题和分类都挂在出题路径上**：

```
ensure_split_for_quiz   ← 唯一调用方 _prepare_from_exams:1885
exam_classify_service   ← 唯一调用方 _prepare_from_exams:1908
```

删掉出题路径之后，**参考题就没有生产来源了**。所以必须补触发点。

### 1.1 切题：已有上传后台，存量靠一次性脚本

```
新卷：file_service.py:177 schedule_exam_split   ← 已有，不用动
存量：exam_questions 现在是 0 行（实测），6 份卷一份都没切过
      → 一次性脚本 backend/scripts/backfill_exam_bank.py
        （逐份 ensure_split + 打印 题数/页数，幂等）
```

### 1.2 分类：知识点详情被打开时懒触发（唯一"需要参考题"的地方）

```
GET /api/notebooks/{id}/files/{file_id}/knowledge-points
  → 本次先返回「已有的映射」（可能为空）
  → 同时在后台排一次该笔记本的分类（双指纹跳过已标的，指纹不符才重标）
```

理由：分类需要知识点，而知识点是"首次出题"才提炼的——上传时可能还没有。**所以分类不能挂在上传上，只能挂在"看知识点"这个动作上。**

复用 P2 已有的双指纹（`points_fingerprint` + `questions_fingerprint`），不加新状态。

**不做「出题时兜底分类」**：出题已经不看试卷了，拉它进来只会重新耦合。

---

## 2. 删除清单（出题链路）

### 2.1 服务层（`quiz_generation_service.py`）

| # | 删什么 | 位置 |
|---|---|---|
| 1 | `_prepare_from_exams` 整段（约 100 行） | `:1863-1963` |
| 2 | `_exam_layouts` | `:1999-2013` |
| 3 | `_prepare_from_questions` | `:2226` 起 |
| 4 | `_question_share` / `_question_count` / `_questions_by_point` / `_used_exam_questions` | 同上，只服务按题路径 |
| 5 | `_exam_units` / `sample_exam_pages` | 两个方法 |
| 6 | **`_seed_points_from_material`** | `:2367-2437`。**v2 修正：它是死代码**（唯一调用方是按题路径），不能进保留清单 |
| 7 | `mode=="exam"` 三处分支 | `:592`、`:783`、`:2160`（`mode` 参数本身本单不删，避免动更多测试） |
| 8 | `source` 穿线：`_render_topic_hint` 的 source 分支（`:495-506`）、`_render_quiz_prompt` / `generate_quiz_with_verification` / `_generate_quiz_by_llm` 的 `source` 参数 | 与 worker `:423` 的传参一起 |
| 9 | `_SOURCE_CATEGORIES` 里的 exam 项 | `:331` |
| 10 | `if source == "past_exam":` 那段 | `:1824` |

### 2.2 接口层

| # | 删什么 | 位置 |
|---|---|---|
| 11 | `CreateQuizSetRequest.source` 字段 | `api/quiz_sets.py:79` |
| 12 | **`api/quizzes.py` 已弃用 generate-job 端点的 source 传递** | `:268-273`、`:316-321`。**v2 补**：不删会 `TypeError` → 500 |
| 13 | `QuizSetItem.exam_split` 字段 + `_exam_split_progress` | `api/quiz_sets.py:129`、`quiz_set_service.py:1197`。新卡不是 `past_exam`，这个进度永远无意义；老卡冻结，不需要它 |

### 2.3 前端

| # | 删什么 | 位置 |
|---|---|---|
| 14 | 生成弹框里的「来源」选择 | `QuizGenerateDialog.vue` |
| 15 | `QuizSetSource` 类型、`source` 请求字段、卡片标题前缀 | `api/quiz-sets.ts`、`quiz-set-cards.ts` |
| 16 | `exam_split` 字段与「正在整理试卷（done/total）」 | `api/quiz-sets.ts:67`、`ArtifactRail` |
| 17 | `exam_question_id` / `source_question_label` 类型与三级回退 | `api/quiz-sets.ts:116`、`lib/exam-import.ts:75-83` |

**v2 修正**：§1 v1 说的 `SourceLabels` 在前端**不存在**（全仓 grep 无此符号），删除清单点错了符号。标题前缀来自后端 `SOURCE_LABELS`。

---

## 3. 必须显式「保留」的东西（v2 新增，评审指出：不写就会被下一个人清掉）

| 保留 | 位置 | 删了会怎样 |
|---|---|---|
| `_LEGACY_TYPE_BY_SOURCE` 与 `submit_answer` 的 quiz_type 校验 | `quiz_submission_service.py:34-37`、`:86` | **老卡提交直接 400，题都做不了** |
| `CASE WHEN s.source='past_exam'` 两处 | `:255`、`:442` | 老卡的做题历史会显示成课件题 |
| 前端 `QuizSetSource` 类型 + `quizTypeOf()` | `api/quiz-sets.ts:426-427` | 它是做题 `quiz_type` 的唯一来源，**不是展示标签** |
| `quiz_sets.source` 列 | 库 | 老卡有值（实测 2 行），删了历史页会错 |
| `SOURCE_LABELS` 的读取点 | `quiz_set_service.py:791`、`:1101`（`_default_title`） | 老卡标题与校验 |

新卡一律写 `source='material'`。

---

## 4. 三个决策（用户已拍板）

### 决策一：`source` 参数删掉，但走 `quiz_types` 的先例

用户原话：「删，别让旧的参数影响决策」。

**实现必须照 `quiz_types` 那条先例**：枚举**留在 API 层**、服务层判 400。

```python
# CreateQuizSetRequest 保留字段但标成"不再接受"
source: Literal["material", "past_exam"] = "material"

# 服务层 create()：
if source != "material":
    raise BadRequestError("试卷已并入题库，不再单独出题；试卷的题可在知识点里作为参考题查看")
```

**为什么不能真删字段**：Pydantic 会先 422，验收 #2 那条 400 根本写不出来。而且删了字段，老客户端传 `source` 会被静默忽略（`extra="ignore"`），用户拿到一套课件题却以为在出试卷题。

**加一条可观测**：请求里出现 `source` 就记 `quiz_set_source_ignored`（排查时能查到还有老客户端在传）。

### 决策二：`quizzes.exam_question_id` / `source_question_label` 删列

用户原话：「如果他们不是题库的话，就删了吧。我们出题只用题库里的真题作为参考，不直接写真题」。

**已核实无数据损失**：共享库里 `quizzes.exam_question_id IS NOT NULL` = **0 行**（评审引用的是验证报告里的历史输出，那次验证跑完自己清干净了）。

迁移 029 两句 `DROP COLUMN`，同时删三处引用：`_save_quiz` 的 INSERT（`:2662-2666`）、`_quiz_item`（`quiz_set_service.py:1150-1174`）、`duplicate`（`:1000-1023`）。

**代价（要认）**：老卡（2 张 `past_exam` 卡）的引用退化为页码，不再显示「第 3 题（第 2 问）」。它们的题本来也都是按页出的，退化成页码其实更准。

### 决策三：前端不呈现试卷，后端只做兜底校验

用户原话：「我们干脆别在页面里呈现试卷文件不就行了吗」。

```
出题弹框的「来源」只列 category='material' 的文件
→ 用户勾不到试卷
```

后端保留校验（防老前端/直调接口）：`validate_file_ids` 已经按 category 过滤（`quiz_generation_service.py:1318-1361`），`source` 固定 material 后试卷天然落进 `invalid`。**只需把 `:1354` 那句含糊的「类型不符」改成「试卷不能作为出题来源」**。

---

## 5. 参考题查询（v2 重写，评审指出原 SQL 有错 id）

### 5.1 原稿的错在哪

```
§3.1 写的是  WHERE e.point_id = :point_id
而 _knowledge_points 返回的 id 是 quiz_set_knowledge_points.id（quiz_set_service.py:1264-1290）
knowledge_point_evidence.point_id 指 notebook_knowledge_points.id
→ 传套卡行 id 进去，恒 0 行，不报错、静默空
```

### 5.2 正确的取法（一条批量 SQL，不是 N+1）

```sql
SELECT k.point_id,
       q.number, q.sub_number, q.page_from,
       f.original_filename
  FROM quiz_set_knowledge_points k
  JOIN knowledge_point_evidence e ON e.point_id = k.point_id
  JOIN exam_questions q           ON q.id = e.exam_question_id
  JOIN files f                    ON f.id = q.file_id
 WHERE k.set_id = :set_id
   AND e.exam_question_id IS NOT NULL
 ORDER BY k.point_id, q.number, q.sub_number
```

**列表里不带 `stem` / `answer`**（都是 `text`，`answer` 还会是跨页拼接的整段）：40 个点 × 3 道 = 120 条，带上会到几十 KB。列表只要 `number / sub_number / page_from / file_name`（prototype 的「真题 2024 第 3 题(2)」正好只要这些），点开某道题再取题干与答案。

### 5.3 要改的接口

| 接口 | 改什么 |
|---|---|
| `GET …/files/{file_id}/knowledge-points` | 返回里每条点加 `reference_questions`；**且必须先补 `point_id` 到 `KnowledgePointItem`**（`api/files.py:51` 现在没有这个字段，`read_points` 也刻意丢了它） |
| `GET /api/quiz-sets/{id}` 的 `knowledge_points` | 同上（`quiz_set_service._knowledge_points`） |

### 5.4 已知边界

- 老卡的 `quiz_set_knowledge_points.point_id` 是 NULL（P1 之前的行）→ 老卡永远没有参考题。写明。
- 重标会让参考题换人（`p2-byquestion-verify.txt` 记着实测：两次分类给出不同题）→ 界面上参考题会变，接受。
- **`reference_questions` 只对"已切且已标"的卷有值**；存量 6 份靠 §1.1 的脚本。

---

## 6. 界面位置（v2 修正，评审指出指错了地方）

应用里**没有**独立的「知识点 tab」（那只是 prototype 里的表达）。真实的两处：

| 位置 | 显示什么 |
|---|---|
| `FilePanel` 的资料折叠区「这份资料的知识点（N）」 | 每条点后面加「真题 2024 第 3 题(2)」 |
| `QuizSetDetail` 的「本套覆盖的知识点」 | 同上；做题页的知识点提示也用它 |

**prototype 那句要改**：`harness-v2.html` 里写着「出题时会自动作为真题证据」，与 §0「不再参与生成」**相反**。改成「试卷的题会挂到知识点上，作为参考题查看」。

---

## 7. 老卡（`source='past_exam'`，实测 2 张）的处理（v2 新增）

| 动作 | 结果 |
|---|---|
| `GET /api/quiz-sets/{id}` | **200**，quizzes 齐、`knowledge_points` 不炸、`exam_split` 字段已删（前端同步删） |
| 做题 `POST …/submit?quiz_type=past_exam_quiz` | **200**（靠 §3 保留的那三处） |
| `GET /api/user/quiz-history` | 老行仍显示为试卷题（靠 `CASE WHEN`） |
| **`duplicate`（重练）** | 克隆出来的新卡 `source='past_exam'`（`:989` 照抄），而这条路已不能建卡 |
| **「补全」（fill_failures）** | **400「这套是旧版试卷卡，不能再补题；可以重练或新建」**。理由：补全靠 worker 的 `_prepare_sources`，而 exam 路径已删——不拦会把它当课件资料用，prompt 写「课件片段」，出一堆错题 |

---

## 8. 迁移 029

```sql
ALTER TABLE quizzes DROP COLUMN IF EXISTS exam_question_id;
ALTER TABLE quizzes DROP COLUMN IF EXISTS source_question_label;
```

`models.py` 同步删两字段。**不删** `notebook_knowledge_points` / `knowledge_point_evidence` / `exam_questions` / `exam_page_extractions` / `exam_classifications` / `quiz_sets.source`。

---

## 9. 测试影响面（v2 重写，评审指出漏了 6 处）

**删整个文件**：

- `tests/test_p2_quiz_from_questions.py`（417 行）。全仓无别处 import；`_quiz_payload` / `_create_set` 是文件私有。

**删部分**：

| 文件 | 删什么 |
|---|---|
| `test_quiz_q1_acceptance.py` | E1 `:816-857`、E2 `:862-899`。**但 `_create_set` / `_quiz_payload` / `_run_worker` 等 helper 必须留**——`test_p1_notebook_points_acceptance.py:56-64` 从它 import |
| `test_p1_notebook_points_acceptance.py` | `_REGRESSION_NODES`（`:71-75`）里对 E1/E2 的引用改成注释说明（它只是文档常量） |
| `test_p2_exam_classify.py` | `:217-250`「公开路径」那半段。**v2 修正：整个保留是错的** |
| `test_p2_exam_split_race.py` | `:134-215` ②「不出双份题」。① 那半段不受影响 |
| `test_p2_exam_ui_api.py` | `:98-149` 造 past_exam 卡问 `exam_split` → 改成直接插行 |
| `test_quiz_generation_seam.py` | `:288` `_new_set("past_exam")` |
| `test_quiz_q2_file_points.py` | `:690-726`「试卷不参与文件级提炼」——这条路径没了 |
| `test_quiz_materials.py` | `:347-359` `validate_file_ids` 的 past_exam 分支 |

**保留**：`test_p2_exam_split.py`、`test_p2_exam_bank_db.py`、`test_p2_vision.py`（切题链路没动）。

---

## 10. 验收（v2 重写，删伪的、补老卡）

| # | 用例 | 断言 |
|---|---|---|
| 1 | 建卡不带 source | 成功，`source='material'` |
| 2 | 建卡带 `source="past_exam"` | **400**，文案含「试卷已并入题库」 |
| 3 | 请求里出现 source | 记一条 `quiz_set_source_ignored` |
| 4 | 课件出题 | 5 道题，引用是页码/章节（`exam_question_id` 列已不存在） |
| 5 | **勾选里含试卷文件** | 400「试卷不能作为出题来源」 |
| 6 | **参考题挂得上** | 切题 + 标完之后，知识点详情里该点有 `reference_questions`，含题号与文件名 |
| 7 | **参考题不影响出题** | 同一份课件，出题的证据全部来自 `chunk_id`（不是题目） |
| 8 | **谁触发分类** | 打开知识点详情 → 后台排一次分类；再打开一次不重复排（双指纹） |
| 9 | **老卡详情 200** | 2 张 `source='past_exam'` 的卡：quizzes 齐、`knowledge_points` 不炸 |
| 10 | **老卡做题 200** | `submit?quiz_type=past_exam_quiz` 仍成功，历史列表仍显示为试卷题 |
| 11 | **老卡补全 400** | 文案说明旧卡不能补题 |
| 12 | **弃用端点** | `POST /api/quizzes/generate-job` 带 `past_exam_quiz` → 同一个 400 文案（不是 500） |
| 13 | **存量脚本** | `backfill_exam_bank.py` 连跑两次幂等；跑完 `exam_questions` 行数 > 0 |
| 14 | 迁移幂等 | 029 连跑两次无报错 |
| 15 | 不回归 | 课件按节出题（A6）行为不变；全量测试全绿 |

**删掉的伪验收**：v1 的 #1（默认值，不动代码也绿）、#4（列没了写不出来）、#6（路径删了不可能失败）、§8 那句「老卡打不开 → 验收 #2 顺带验」（#2 是建卡 400，与读老卡无关）。

---

## 11. 风险

| 风险 | 处置 |
|---|---|
| 参考题永远为空 | §1 的两个触发点；验收 #6/#8 钉住 |
| 存量 6 份卷不切 | §1.1 一次性脚本；验收 #13 |
| 老卡做不了题 | §3 显式保留三处；验收 #9/#10 |
| 老卡补全走错路径 | §7 400 拦掉；验收 #11 |
| 删列丢数据 | 实测 0 行；迁移前仍 dump 一份到 `backend/.backups/029/` |
| 参考题让详情响应变大 | 列表不带 stem/answer；要题干时再取 |

---

## 12. 明确不做

- 不改视觉切题链路（`exam_split_service`）
- 不改闭集分类算法（`exam_classify_service`）
- 不删五张表
- **不合并两条路——是把两条路删成一条**
- 不动 `quiz_sets.source` 列（老卡有值）
