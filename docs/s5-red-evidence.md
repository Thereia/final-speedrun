# S5 证据：15 条验收的红证据 + 两套测试的原始输出

> 2026-11-28。分支 `s5-exam-out`。施工单：`docs/archive/spec-s5-exam-out-of-quiz.md`。
> 库：共享 PostgreSQL（VM 已起）。模型、视觉、分类一律打桩，全程一条网络请求都不发。

## 1. 「每条先跑红」怎么验的

用例是**先写断言、再注入破坏**验的：把被测的那条不变量改坏，跑那一条用例，记 RED，
然后还原。这样验的是「这条断言真的会红」，比「在旧代码上跑一遍」更强——旧代码上有些
用例（#1/#7/#10/#15）本来就该绿，它们是**不回归**的钉子，不是新功能的钉子。

| # | 用例 | 注入的破坏 | 结果 |
|---|---|---|---|
| 1 | 建卡不带 source 写 material | `create()` 里写 `source="past_exam"` | RED |
| 2 | 带 `source="past_exam"` → 400 | 服务层 + 接口层两道校验都拆掉 | RED |
| 3 | 请求里出现 source 记日志 | 把 `if "source" in req.model_fields_set` 改成 `if False` | RED |
| 4 | 出处全是 chunk、两列已不在 ORM 上 | `_save_quiz` 写 `source_chunk_ids = None` | RED |
| 5 | 勾选含试卷 → 400 | 400 文案去掉「试卷不能作为出题来源」 | RED |
| 6 | 参考题挂得上 | `reference_questions()` 直接 `return {}` | RED |
| 7 | 参考题不进生成 | 往 evidence 里塞一道试卷题的 id 当 chunk id | RED |
| 8 | 打开知识点详情排一次分类 | 删掉 `file_service` 里的 `schedule_classify(...)` | RED |
| 9 | 老卡详情 200 且不再有 exam_split | 把 `exam_split` 字段加回 `QuizSetItem` | RED |
| 10 | 老卡做题 200、历史仍是试卷题 | 历史 SQL 的 `CASE WHEN` 改成 `'material_quiz'` | RED |
| 11 | 老卡补全 400 | 拆掉 `fill_failures` 的 `source != "material"` 守卫 | RED |
| 12 | 弃用端点同一个 400 | `except (BadRequestError, ValidationError)` → 只接 `ValidationError`（会落到 500） | RED |
| 13 | 存量脚本连跑两次幂等 | 拆掉「`exam_layout` 非空就跳过」 | RED |
| 14 | 迁移 029 连跑两次 | 拆掉「两列都没了就别读备份」的守卫（第二遍去 SELECT 已删的列） | RED |
| 15 | 课件按节出题铺开 | `_plan_section_quotas(units[:1], ...)`（只给第一节名额） | RED |

两处第一版注入**没打中**，记下来是因为它们本身说明了实现的结构：

- #2 只拆服务层那道 → 仍然绿：接口层那道还在挡着（刻意的双保险，两道都要拆才红）
- #9 往 `_summary()` 里加 `exam_split` → 仍然绿：`QuizSetDetail(**fields)` 会把响应模型
  不认识的键丢掉。真正能让它红的是**把字段加回响应模型**，那条才是「字段回来了」的定义
- #14 把 `DROP COLUMN IF EXISTS` 改成 `DROP COLUMN` → 仍然绿：`_column_exists` 里
  `continue` 让 DDL 根本没发出去。幂等的真正实现是那道守卫，注入要打在它上面

## 2. 最终四套的原始输出

```
$ cd backend && .venv/Scripts/python.exe -m pytest -q
468 passed, 293 deselected, 14 warnings in 15.11s

$ cd backend && .venv/Scripts/python.exe -m pytest -q -m integration
293 passed, 468 deselected, 1965 warnings in 85.33s (0:01:25)

$ cd frontend && pnpm test
 Test Files  45 passed (45)
      Tests  390 passed (390)

$ cd frontend && pnpm exec vue-tsc --noEmit
（无输出 = 通过）
```

基线（开工前，main = `c3c4de9`）：后端 468 / 290，前端 386。
现在 468 / 293，前端 390：integration 少 12 条（随试卷出题路径一起删的）、多 15 条
（本单验收）；前端多 4 条（参考题 3 条 + 出处退化 1 条）。

## 3. 库内事实（迁移 029 之前实测）

```
SELECT count(*) FROM quizzes                                            => 24
SELECT count(*) FROM quizzes WHERE exam_question_id IS NOT NULL         => 0
SELECT count(*) FROM quizzes WHERE source_question_label IS NOT NULL    => 0
SELECT count(*) FROM quiz_sets WHERE source = 'past_exam'               => 2
SELECT count(*) FROM exam_questions                                     => 0
SELECT count(*) FROM files WHERE category = 'exam'                      => 6
SELECT count(*) FROM notebook_knowledge_points                          => 0
SELECT count(*) FROM knowledge_point_evidence WHERE exam_question_id IS NOT NULL => 0
SELECT count(*) FROM exam_classifications                               => 0
```

与施工单写的一致：两列 0 行（删列无数据损失）、2 张老卡、6 份卷一份都没切过。

## 4. §9 那 8 处测试改动的逐条说明

| 文件 | 删了什么 | 留了什么 |
|---|---|---|
| `tests/test_p2_quiz_from_questions.py` | **整个文件**（按题出题那条路的 6 条用例） | — |
| `tests/test_quiz_q1_acceptance.py` | E1「试卷按页出题」、E2「不同页」；另按新签名去掉 `_render_quiz_prompt(source=…)` 与 `_create_set(source=…)` | `_create_set` / `_quiz_payload` / `_run_worker` / `_Chat` / `chat` 全部保留（`test_p1`、`test_quiz_q2`、S5 验收都在 import） |
| `tests/test_p1_notebook_points_acceptance.py` | `_REGRESSION_NODES` 里 E1/E2 两条，改成一句注释说明「随路径删掉了，不是失效」 | A6（按节出题）那条 |
| `tests/test_p2_exam_classify.py` | #8「分类后能按点出题」整段（它走的是被删的公开路径） | #12 / #14 / #15 / #16 / #17；分类算法一条没动 |
| `tests/test_p2_exam_split_race.py` | ②「一套卡不把同一道题用两次」 | ①「两条路同时切同一卷不出双份题」；顺带把 `quiz_side._exam_split` 换成第二个 `ExamSplitService` 实例（生产代码里那个属性删了） |
| `tests/test_p2_exam_ui_api.py` | 「造 past_exam 卡问 exam_split」 | 改成直接插行 + 断言**没有** `exam_split`（老卡详情 200），改名为 `test_past_exam_card_detail_is_readable_without_split_progress` |
| `tests/test_quiz_generation_seam.py` | `_new_set("past_exam")` 那张卡、以及它那条「试卷来源题目行形状一样」的断言 | 课件两条（凭常识 / 带片段）的出处列断言 |
| `tests/test_quiz_q2_file_points.py` | 「试卷不参与文件级提炼」整段 | 其余 11 条（文件级清单的所有行为） |
| `tests/test_quiz_materials.py` | `validate_file_ids` 的 past_exam 分支（改成「含试卷 → 400」）；接口层那条「试卷来源能受理」→「400 试卷不能作为出题来源」 | 其余全部 |

**施工单没列、但不改就红的四处**（都随代码一起改，否则那些提交跑不过）：

| 文件 | 为什么 |
|---|---|
| `tests/test_p2_defects.py` | ②③④ 三条都造 `source='past_exam'` 的卡（`_create_set` 直接 400）。只留 ① 每页预算 |
| `tests/test_p2_exam_bank_db.py` | 断言里含 `quizzes.exam_question_id` / `source_question_label` 两列存在（029 删了）。另加一条收尾：028 的 `apply()` 会把这两列加回来，跑完要还原 |
| `tests/test_quiz.py` | 弃用端点那条用例带 `quiz_type: past_exam_quiz` 期望 200；改成 `material_quiz`（`past_exam_quiz` → 400 由验收 #12 钉） |
| `tests/test_quiz_sets_api.py` | 建卡用例用 `source="past_exam"` 期望 201；改成默认（`material`），400 那条由验收 #2 钉 |
| `tests/test_file_points_api.py` / `test_quiz_materials.py` | 知识点响应多了 `point_id` / `reference_questions` 两个键，三处「按整份字典断言」改成按字段断言 |
