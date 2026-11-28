# Q5 施工单（第 2、4、5 步）：判完才给什么 v2

> 2026-11-28。**迁移 032**（一列：`judge_verdict`）。上游：填空已接入 AI 判卷。
> 第 3 步（异步）不在本单。v2 按评审重写：补齐四个出口、verdict 落库、丢弃改降级。

---

## 0. 一句话

**填空/简答提交时不泄漏答案，判完才按 `verdict` 给不同东西**；顺带选择题改比选项下标。

### 0.1 v2 修掉的六处（评审指出）

| # | 问题 | 修法 |
|---|---|---|
| 1 | **答案有四个出口，施工单只算了一个** | 提交响应 / 详情 `latest_attempt` / 答题历史列表 / 重判响应，四处同一口径 |
| 2 | **`verdict` 不落库，partial 无判据** | 迁移 032 加 `judge_verdict`。用 `judge_reason` 的字符串前缀当协议是错的设计 |
| 3 | **partial 判完就锁死** | `regrade` 放开：`partial` 也能重判（它本就是"没答全"，用户可能想再答一次） |
| 4 | **丢弃那道题会让 worker 当成"位置被占"** | **改回降级**（现在就是降级成填空 + 记 `quiz_options_mismatch`），只把判据从「互为子串」收紧到「normalize 后相等」 |
| 5 | **`feedback` 与 `reason` 两个字段净增一个** | 只留一个：`judge_reason` 就是给用户看的那段（prompt 里的 `reason` 本来就是"给学生看的"） |
| 6 | **「数值核对」那行会拼进用户看到的文字** | 判对 / partial 时只进日志；判错时才拼进 `judge_reason`（那时给答案是对的） |

---

## 1. 提交时返回什么

### 1.1 四个出口的同一张表

| 题型 / 结论 | `correct_answer` | `explanation` | `judge_reason` | `judge_verdict` |
|---|---|---|---|---|
| 选择题 | ✅ | ✅ 解析 | — | `correct` / `incorrect` |
| 填空/简答 · `correct` | ❌ null | ❌ null | ✅ 评价 | `correct` |
| 填空/简答 · `partial` | ❌ null | ❌ null | ✅ 评价（含缺什么） | `partial` |
| 填空/简答 · `incorrect` | ✅ | ❌ null | ✅ 答案式说明 | `incorrect` |
| 填空/简答 · 判卷失败 | ❌ null | ❌ null | 「判卷失败，可点重判」 | null |

**分叉按 `judge_verdict`，不按 `is_correct`**（partial 落 `false`，但展示上算小错）。

### 1.2 四个出口必须同一口径

| 出口 | 位置 | 要改什么 |
|---|---|---|
| **提交响应** | `quiz_submission_service.py:241-249` | 按 §1.1 分叉 |
| **详情 `latest_attempt`** | `quiz_set_service.py:1277-1288` 的 SELECT | **现在根本没取 `judge_reason` 与 `judge_status`**，但前端 `api/quiz-sets.ts:279` 已经在读 `judge_reason` → 刷新后判对只剩一个绿勾，连评价都没了 |
| **答题历史列表** | `quiz_submission_service.py:655` | `correct_answer` 无条件回，响应模型是必填 `str` → 改成 `str \| None` 并分叉 |
| **重判响应** | `api/quiz_sets.py:223-228` + `QuizSetQuestion.vue:192-199` | 现在只回三个字段 → 「failed → 重判成 incorrect → 给答案」这条最该给答案的路径渲染不出答案 |

### 1.3 `_quiz_item` 的 `explanation` 也要改

`quiz_set_service.py:1205` 现在是"答过就给"——一份历史作答就把出题时的**评分要点**贴回页面，与 §1.1 的 null 直接矛盾。改成：只有选择题给。

### 1.4 已知的不对称（接受，但要写下来）

```
选择题：永远给答案 + 解析
填空/简答判对：只有一句「答对了」+ 评价
```

同一屏两种信息密度，用户会当成 bug 报。**条件写死在 §6**：上线后出现任何一条「答对了却看不到答案」的反馈，就加「看参考答案」按钮。

---

## 2. 判卷输出

### 2.1 只留一个用户可见字段

```json
{"verdict":"correct|partial|incorrect",
 "user_value":…, "reference_value":…,
 "covered":[…], "missing":[…],
 "reason":"给用户看的那段话"}
```

**`reason` 就是 feedback**，不新增字段。判卷的其余诊断（verdict / covered / missing / 两个数值）已经全部进 `quiz_judge_done` 日志（`quiz_judge_service.py:334-344`），不需要再有一个只给日志的字段。

### 2.2 `reason` 按 verdict 分叉写（写进 prompt）

```
verdict = correct   → 评价式：肯定他答对了哪一点，一句即可。不复述题干，不给参考答案
verdict = partial   → 评价式：先说答对了什么，再具体说缺哪条要点。不给参考答案
verdict = incorrect → 答案式：给正确结论（参考答案），再说他错在哪
```

### 2.3 「数值核对」那行

现在（`quiz_judge_service.py:231-242`）无条件拼进 `judge_reason`：

```
数值核对：作答 13 / 参考答案 12.5
```

**判对 / partial 时这句等于念出参考答案**，与 §1.1 冲突。改成：

```
verdict == incorrect → 拼进 judge_reason（判错时本来就给答案）
其余                 → 只进日志，不进 judge_reason
```

---

## 3. 迁移 032：`judge_verdict`

```sql
ALTER TABLE user_quiz_history
  ADD COLUMN IF NOT EXISTS judge_verdict varchar(16);

-- 老行回填：只从 is_correct 推，不猜 partial（那时没有这个概念）
UPDATE user_quiz_history
   SET judge_verdict = CASE WHEN is_correct THEN 'correct'
                            WHEN is_correct = false THEN 'incorrect' END
 WHERE judge_verdict IS NULL
   AND is_correct IS NOT NULL;
```

不回填 `is_correct IS NULL` 的行（那是 pending / failed，本来就没有 verdict）。

`models.py` 同步加一列，`nullable=True`。

**为什么必须落库**：`partial` 的分叉只靠 `is_correct` 判不出来；用 `judge_reason` 的「部分正确：」前缀当协议，等于把一个状态拆成「布尔 + 字符串解析」两处，第二处迟早不同步。

### 3.1 `regrade` 放开 partial

```python
# 现在：只认 failed
WHERE judge_status IN ('failed',)

# 改成：failed 或 partial（partial 是"没答全"，用户可能想重判/再答）
WHERE judge_status = 'failed' OR judge_verdict = 'partial'
```

理由：partial 判完就锁死，用户既看不到答案也没有第二次机会。

---

## 4. 选择题比下标

### 4.1 提交契约

```python
class SubmitAnswerRequest(BaseModel):
    user_answer: str
    time_spent_seconds: int
    option_index: int | None = None    # 只有选择题传
```

服务层（**顺序写死，先判题型再判下标**）：

```
① quiz.quiz_type != single_choice 且传了 option_index → 400（不是 500）
② options 不是非空 list 且传了 option_index → 400
③ 0 <= index < len(options) 不成立 → 400
④ 用户答案 = options[index]（**用这个值存库、也用这个值回响应**）
   静默覆盖时记 logger.info("quiz_option_index_used", ...)，否则前端拿旧 options 渲染的 bug 永远看不见
⑤ option_index 缺省 → 回退：用 user_answer 走旧的 normalize_answer 比较
```

**响应里不能用请求传的 `user_answer`**（现在是，`quiz_submission_service.py:245`）——库里存的是 `options[index]`，两处不一致会让「你的答案」在刷新前后是两个字符串。

### 4.2 生成侧：只收紧判据，不丢弃

**现状已经是降级，不是丢弃**（`quiz_generation_service.py:2046-2056`，`STATUS.md` 写着「降级不丢弃」）：

```
correct_answer 与 options 互不匹配 → 降级成填空，记 quiz_options_mismatch
```

**v1 写的"丢弃"是错的**：worker 把返回 `None` 当成「这个位置被占了」，既不计 `failed_count` 也不写 `error_message` → 套卡落 partial、卡片写「已生成 4/5」却没有原因，而补缺额是用户手动点的按钮（自动重试只认 `failed`）。**丢弃等于一个没有解释、也不会被自动补上的洞。**

保留降级，只把判据从「互为子串」收紧到 **normalize 后相等**：

```
现在可能接受「正确答案只是某个选项的子串」→ 点对了也判错
改成：normalize_answer(correct_answer) 必须与某个 normalize_answer(option) 完全相等
      做不到 → 降级成填空 + quiz_options_mismatch（题目仍在、可判、无洞）
```

**改动点在 `generate_one` 的重试循环里，不是 `_save_quiz`**（v1 挂错了位置）。

---

## 5. 要改的代码点

| 位置 | 改什么 |
|---|---|
| `migrations/032_judge_verdict.py` | 新增 |
| `storage/models.py` | `UserQuizHistory.judge_verdict` |
| `services/quiz_judge_service.py` | prompt 的 `reason` 分叉写；数值核对行只在 incorrect 时拼 |
| `services/quiz_submission_service.py` | 提交响应分叉；`option_index` 校验与覆盖；历史列表分叉 |
| `services/quiz_set_service.py` | `_latest_attempts` 取 `judge_reason`/`judge_verdict`/`judge_status`；`_quiz_item` 的 `explanation` 只给选择题 |
| `api/quizzes.py` | `SubmitAnswerRequest.option_index`；响应加 `judge_verdict`；历史项 `correct_answer` 可空 |
| `api/quiz_sets.py` | `regrade` 响应加 `correct_answer`/`judge_verdict`/`judge_reason`；准入放开 partial |
| `services/quiz_generation_service.py` | `generate_one` 里判据收紧（互子串 → normalize 相等） |
| `frontend/QuizSetQuestion.vue` | 选择题传下标；三个展示块；填空+简答按钮都写「提交并判卷」；重判回调接新字段 |
| `frontend/api/quizzes.ts` / `quiz-sets.ts` | 类型 |
| `frontend/QuizHistoryTable.vue` / `UserQuizHistory.vue` | `correct_answer` 类型改可空，按 verdict 分叉渲染 |

---

## 6. 验收

### 6.1 提交响应

| # | 用例 | 断言 |
|---|---|---|
| 1a | 选择题判对 | `correct_answer`、`explanation` 非空，`judge_verdict='correct'` |
| 1b | 选择题判错 | 同上；且断言 **`option_index` 判的**（stub 一个选项文字不匹配但下标匹配的场景） |
| 2 | 填空判对 | `correct_answer is None`、`explanation is None`、`judge_verdict='correct'` |
| 3 | 填空判错 | `correct_answer` 非空、`explanation is None`、`judge_verdict='incorrect'` |
| 4 | **partial** | `correct_answer is None`、`judge_verdict='partial'`、`judge_reason` 含缺失要点 |
| 5 | 简答同上 | #2–#4 对简答各来一遍 |
| 6 | 判卷失败 | 三样全 `None`，`judge_reason` 提示可重判。**标注：只在提交响应上验**（判卷失败的行刷新后被 `judge_status='done'` 过滤掉，详情里不存在） |
| 7 | **数值行不进判对/partial** | stub `verdict=correct`、`user_value=12.5`、`reference_value=12.5` → `judge_reason` **不含**「数值核对」；stub `verdict=incorrect` → 含 |

### 6.2 三个刷新出口

| # | 用例 | 断言 |
|---|---|---|
| 8 | **详情 `latest_attempt` 带评价** | 判对后刷新 → `latest_attempt.judge_reason` 非空（现在为空，因为 SELECT 没取） |
| 9 | **详情 `explanation` 不给填空** | 答过一道填空 → `quiz.explanation is None` |
| 10 | **历史列表分叉** | `/user/quiz-history`：判对的填空 `correct_answer is None`，判错的非空 |
| 11 | **partial 刷新不泄漏** | `verdict=partial` 的作答刷新后 `correct_answer is None`（v1 的 #7 漏了这条） |
| 12 | **重判给答案** | failed 行重判成 incorrect → 响应带 `correct_answer`、`judge_verdict`、`judge_reason`，前端渲染出答案 |

### 6.3 选择题下标

| # | 用例 | 断言 |
|---|---|---|
| 13 | 传下标判对 | `option_index=1` → 取 `options[1]` 比 |
| 14 | 下标越界 | `option_index=9` → 400 |
| 15 | **填空传下标** | 填空题传 `option_index` → **400**（不是 500） |
| 16 | **options 为 NULL** | 填空题/无选项题传 `option_index` → 400（不是 TypeError） |
| 17 | **响应与库一致** | 传 `option_index=1` → 响应 `user_answer` == 库里 `user_answer` == `options[1]` |
| 18 | **覆盖记日志** | 传下标时有一条 `quiz_option_index_used` |
| 19 | 缺省回退 | 只传 `user_answer`（含 `"B. 20%"` 前缀）→ 与改造前结果一致 |

### 6.4 生成侧

| # | 用例 | 断言 |
|---|---|---|
| 20 | **互子串不再接受** | `correct_answer="15"`、options 里有 `"15%"` 与 `"20%"` → 不因"子串"判对，按 normalize 相等判；做不到则降级成填空 + `quiz_options_mismatch` |
| 21 | **降级不丢弃** | 降级时这道题**仍写库**（`quiz_type='fill_blank'`），套卡题数不变 |

### 6.5 会改掉的三条旧断言（必须点名，不许放松）

```
frontend/src/tests/quiz-set-detail.test.ts:749-750   要求「判卷失败仍显示标准答案」→ 改成「判卷失败不显示答案」
frontend/src/tests/quiz-set-detail.test.ts:861-893   partial 用例带了 correct_answer → 改成不带
backend/tests/test_q4_short_answer_db.py:293         断言参考要点出现在 correct_answer 里 → 改为断言不出现
```

### 6.6 不回归

| # | 用例 | 断言 |
|---|---|---|
| 22 | 三套全量 | `cd backend && pytest -q` / `pytest -q -m integration` / `cd frontend && pnpm test && pnpm exec vue-tsc --noEmit` |

---

## 7. 风险

| 风险 | 处置 |
|---|---|
| **判对看不到答案，用户会当 bug 报** | 接受为已知不对称。**上线条件写死**：出现任何一条「答对了却看不到答案」的反馈，就加「看参考答案」按钮，不等攒量 |
| partial 判完锁死 | `regrade` 已放开 partial |
| partial 落 `is_correct=false` 仍算进「答错」 | 套卡统计与卡片上的黄色「小错」是两套口径。**记录即可**，别改统计 |
| 旧前端传带前缀的文字 | 回退分支走 `normalize_answer`（会剥 `B.` 前缀），已有用例钉住 |
| 降级成填空让选择题变少 | 记 `quiz_options_mismatch` 统计发生率；持续高说明生成 prompt 需要改，不是本单 |
| 老行 `judge_verdict` 回填 | 只从 `is_correct` 推，`is_correct IS NULL` 的行留空 |

---

## 8. 不做

- **异步判卷**（第 3 步，另开一单）
- 分数、把握值（已定只看对错）
- 坏题报告入口（观察项）
- 「看参考答案」按钮（按 §7 的触发条件再上）
- 草稿保存、多选题、图片题
