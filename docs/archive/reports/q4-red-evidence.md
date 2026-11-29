# Q4 验收证据：16 条，每条先跑红

> 2026-11-28。施工单：`spec-q4-short-answer.md`（v2）。
> 红 = 在 **Q4 之前的代码**（`6f2e2a2`，Q3 合并后）上失败；绿 = 现在通过。

## 怎么跑

```bash
# 绿（当前分支 q4-short-answer）
cd backend && python -m pytest -q                                  # 500 passed
cd backend && python -m pytest -q -m integration                   # 318 passed
cd frontend && pnpm test && pnpm exec vue-tsc --noEmit             # 411 passed / exit 0

# 只跑 Q4 的用例
cd backend && python -m pytest -q -m integration \
  tests/test_migration_030_quiz_type.py tests/test_q4_short_answer_db.py
cd backend && python -m pytest -q tests/test_q4_short_answer.py tests/test_q4_judge.py
cd frontend && pnpm test -- quiz-set-detail
```

红证据的取法：把 Q4 的四个用例文件拷到 `6f2e2a2` 的干净 worktree 上跑
（`git worktree add ../q4-red 6f2e2a2 --detach`），再跑一支只读探针问
「这几件事现在的代码表达得了吗」。共享库那时**已经**有 `quiz_type` 列（迁移先跑），
所以红是「代码没有这一列/这条路径」，不是「库没升级」。

## 16 条

| # | 用例 | 用例在哪 | 红（Q4 之前） | 绿 |
|---|---|---|---|---|
| 1 | 建卡允许简答（`quiz_types=["single_choice","short_answer"]` 不再 400） | `test_q4_short_answer.py::test_short_answer_is_an_allowed_quiz_type`、`test_quiz_q1_acceptance.py::test_short_answer_is_allowed_since_q4` | 探针：`400 拒绝：暂不支持简答题（判分链路要先改成模型判卷）` | 归一化后是 `["single_choice","short_answer"]`；走接口 `POST /api/quiz-sets` 返回 201，库里 `quiz_types` 一致 |
| 2 | 题型写进库、与 `slot % len(allowed)` 一致 | `test_q4_short_answer_db.py::test_generated_quizzes_record_their_type` | 探针：`_save_quiz` 没有 `quiz_type` 形参；裸 INSERT 缺这一列直接 `NotNullViolationError: quizzes 的列 quiz_type 中的 NULL 值违反非空约束` | 两题分别是 `single_choice` / `short_answer`，与 `allowed[slot % len]` 逐条相等 |
| 3 | 迁移 030 幂等（连跑两次不报错、老行都有值、NOT NULL 生效） | `test_migration_030_quiz_type.py::test_migration_is_idempotent` | 迁移文件不存在（`spec.loader.exec_module` 抛 `FileNotFoundError`） | 第一次 `backfilled>=1` / `not_null_added=True`，第二次 `backfilled=0` / 两个 `*_added=False`；`quiz_type IS NULL` 的行数为 0；不写这一列的插入被库拒掉 |
| 4 | **回填按 options 判，不按 slot** | `test_migration_030_quiz_type.py::test_backfill_uses_options_not_slot_rotation` | **反证**：把回填换成 `slot % len(quiz_types)` 再跑，`assert 'fill_blank' == 'single_choice'` 失败（造的行是「options 有值、slot=1」） | 按 options 回填得 `single_choice`；无选项那行得 `fill_blank` |
| 5 | 简答生成：`options IS NULL`、答案是多行要点 | `test_q4_short_answer_db.py::test_generated_quizzes_record_their_type`、`test_q4_short_answer.py::test_short_answer_requirement_asks_for_bullet_points` | 简答分支不存在：prompt 里没有「要点式参考答案」，题型放行就 400 | 简答产物 `options is None`，`correct_answer` 含换行（多行要点）；prompt 里是简答那一段而不是填空/选择那段 |
| 6 | 简答判对 | `test_short_answer_covering_all_points_is_correct` | `services.quiz_judge_service` 不存在（`ModuleNotFoundError`） | `is_correct=true`、`judge_status='done'`，响应带回要点式参考答案 |
| 7 | 简答判错 | `test_short_answer_with_wrong_content_is_incorrect` | 同上 | `is_correct=false`，`judge_reason` 保留模型那句话 |
| 8 | 部分正确 | `test_partial_answer_is_wrong_but_reason_names_missing_points`、`test_q4_judge.py::test_partial_verdict_stays_wrong_and_names_the_missing_points` | 同上 | `is_correct=false`，理由是 `部分正确：命中 1/3 条要点，缺：…` |
| 9 | 空话判错（答「对的」） | `test_filler_answer_is_incorrect`、`test_q4_judge.py::test_judge_prompt_carries_question_reference_and_answer` | 同上（没有判卷入口，答「对的」只可能被文本比较判错，而不是被判卷判错） | `is_correct=false`；判卷 prompt 里写着第 4 条规则与「对的」这个反例 |
| 10 | 判卷失败：异常 / 超时 / 429 → `failed` + `is_correct IS NULL` + 提交仍 200 | `test_judge_failure_keeps_the_submission_successful`（三参数化） | 同上；且 `is_correct` 在响应模型里是 `bool`（不接受 null） | 三种失败都落 `failed` / NULL，响应 `judge_status='failed'`、`judge_reason` 说「可点重判」 |
| 11 | 坏 JSON 重试（第一次非 JSON、第二次正常 → done，模型被调 2 次） | `test_q4_judge.py::test_bad_json_is_retried_once` | 同上 | `stub.calls == 2`，判出 `correct` |
| 12a | 重判幂等（failed 可重判、done 重判 409、没作答 404） | `test_regrade_only_works_on_failed_rows`、`test_regrade_without_any_attempt_is_404` | 探针：`quiz-sets` 路由只有 4 条，`有 regrade 路由？False` | failed → 重判成 `done`；已 done → `ConflictError`（409）且模型没被调；没作答 → 404 |
| 12b | **并发重判只调一次模型** | `test_concurrent_regrade_calls_the_model_once` | 没有 regrade 端点，无从并发 | 第一个请求卡在模型里时，第二个立即 409；`chat.calls == 1` |
| 13 | 统计分母（一题 done + 一题 failed → 分母 1） | `test_failed_judgement_is_not_in_the_denominator` | `_set_stats` 能算分母，但**产生不出** `failed` 行（没有判卷），所以这条只能跟 #10 一起红 | `attempted=1 / correct=1 / accuracy=1.0`；全局历史 `unique_quizzes=1` |
| 14 | 选择/填空不回归 | `test_choice_and_fill_blank_stay_text_compare` | 这条在 Q4 之前**也是绿的**（不回归就是这意思） | 仍绿：两题都是 `judge_status='done'`，判卷模型 `calls=0` |
| 15 | **判卷在事务外**（判卷期间另一条连接能读到 pending 行） | `test_judging_holds_no_connection` | 没有判卷调用，也就没有「判卷期间」 | 池只有 1 条时：判卷挂起期间 `pool.checkedout() == 0`，另一条会话 2s 内读到 `judge_status='pending'` 且 `is_correct IS NULL`；判完仍是 0 |
| 16 | 聚合标「N 题未判」（5 答 3 failed） | `test_aggregate_flags_unjudged_questions`（接口层）、`quiz-set-detail.test.ts` / `quiz-history-labels.test.ts`（界面） | 探针：`_set_stats([]) = {'total':0,'attempted':0,'correct':0,'accuracy':0.0}` —— 没有能表达「未判」的字段 | 详情 `stats.unjudged == 3` 而 `accuracy == 1.0`（2/2）；历史 `unjudged_quizzes == 3`；界面在正确率旁写「3 题未判」 |

## 红证据原文（摘）

```
# 探针（q4-red worktree，跑在 6f2e2a2 上）
== #1 建卡允许简答 ==
  400 拒绝：暂不支持简答题（判分链路要先改成模型判卷）
== #2 题型写进库 ==
  _save_quiz 参数：['self','set_id','slot','lease_token','question','correct_answer',
                    'options','explanation','evidence','knowledge_point']
  有 quiz_type 形参？False
== #16 统计能表达「未判」吗 ==
  _set_stats([]) = {'total': 0, 'attempted': 0, 'correct': 0, 'accuracy': 0.0}
== #12 重判入口存在吗 ==
  quiz-sets 路由：['/quiz-sets', '/quiz-sets/{set_id}',
                  '/quiz-sets/{set_id}/duplicate', '/quiz-sets/{set_id}/fill-failures']
  有 regrade 路由？False
== #6-#11/#15 判卷模块存在吗 ==
  No module named 'services.quiz_judge_service'

# #4 反证：把 030 的回填换成 slot % len(quiz_types)
>           assert await _quiz_type(db, choice) == "single_choice"
E           AssertionError: assert 'fill_blank' == 'single_choice'
E             - single_choice
E             + fill_blank
tests/test_migration_030_quiz_type.py:159: AssertionError
FAILED tests/test_migration_030_quiz_type.py::test_backfill_uses_options_not_slot_rotation
1 failed, 1 passed
```

## 迁移 030 在共享库上的执行

```
跑前：quizzes 24 行（15 行 options 是非空数组、9 行 NULL，0 行空数组）
      information_schema 里没有 quiz_type

$ python migrations/030_quiz_type.py
{"executed": true, "column_added": true, "backfilled": 24, "not_null_added": true,
 "distribution": {"fill_blank": 9, "single_choice": 15}}

跑后：24 行全部有值 —— 15 single_choice / 9 fill_blank，与「有没有 options」逐行一致
      NOT NULL 生效（不写这一列的 INSERT 被拒）

第二次跑（幂等）：
{"executed": true, "column_added": false, "backfilled": 0,
 "not_null_added": false, "distribution": {"fill_blank": 9, "single_choice": 15}}

如果改用 slot % len(quiz_types)：同一份数据有 12 行会落到另一个题型上
（实测 SQL 对账：quiz_type IS DISTINCT FROM 「按 slot 算出来的那个」= 12 行）
```

## 两条已知限制

1. **重判只接 `failed`，不接 `pending`**（施工单 §4.4 写的是 `IN ('failed','pending')`）。
   `pending` 的语义是「已经有人认领、正在判」，把它也放进 claim 条件，第二个并发请求
   在行锁释放后条件仍成立 → 一人一次模型调用，正是 #12b 要防的。代价：进程被 kill
   在 claim 与回写之间的行会停在 `pending`，读侧按「没答过」处理（只认 `done`），
   用户重答一次即一条新记录。
2. **刷新后看不到「判卷失败 + 重判」**：详情只回已判的作答（024 的口径，本单不动），
   所以判卷失败那一行刷新后会退回答题表单。用户重答一次即可（那是一次新尝试）。
   「重判」按钮只在刚提交失败的那一屏出现。
