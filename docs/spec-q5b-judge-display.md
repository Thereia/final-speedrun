# Q5 施工单（第 2、4、5 步）：判完才给什么

> 2026-11-28。**不新增迁移。** 上游：填空已接入 AI 判卷（`needs_judge != single_choice`）。
> 第 3 步（异步）**不在本单**，另开一单。

---

## 0. 一句话

**填空题和简答题，提交时不泄漏答案，判完才按对错给不同东西**：正确或小错给评价，错误给答案。顺带把选择题改成比选项下标。

### 0.1 现在的问题（读代码核实）

```python
# quiz_submission_service.py:241-249 提交响应
return {
    "is_correct": ..., "judge_status": ..., "judge_reason": ...,
    "correct_answer": correct_answer,   # ← 无条件给，填空/简答也一样
    "quiz": {..., "explanation": quiz.explanation},  # ← 出题时写的解析，无条件给
}
```

```
① 填空/简答提交后立刻拿到参考答案 + 解析
   判卷结论后到（同步也要等 10s）→ 顺序是反的：先看答案，再看对错
② 正确与错误返回同一种东西（reason + answer + explanation）
   用户看不出"你在夸我"还是"你在纠正我"
③ 选择题前端把**选项文字**当答案提交，后端用 normalize_answer 比文本
```

### 0.2 三条改动

| 步 | 改什么 |
|---|---|
| 2 | 填空/简答**不返回** `explanation`；`correct_answer` 只在判错时返回 |
| 4 | 判卷输出加 `feedback`，按 verdict 分叉措辞（评价 / 答案），落 `judge_reason` |
| 5 | 选择题前端传 `option_index`，后端取 `options[index]` 比；生成时校验正确答案在选项里 |

---

## 1. 第 2 步：提交不给答案

### 1.1 返回什么

| 题型 | `correct_answer` | `explanation` | `judge_reason` |
|---|---|---|---|
| 选择题 | ✅ 总是给 | ✅ 总是给（解析） | 无（当场判完） |
| 填空 / 简答 · 判对 | ❌ `null` | ❌ `null` | ✅ 评价 |
| 填空 / 简答 · 部分对 | ❌ `null` | ❌ `null` | ✅ 评价（含"缺什么"） |
| 填空 / 简答 · 判错 | ✅ 给 | ❌ `null` | ✅ 答案式说明 |
| 填空 / 简答 · 判卷失败 | ❌ `null` | ❌ `null` | 一句"判卷失败，可点重判" |

**`explanation` 对填空/简答一律不给**：它生成时写的是「评分要点」，对用户没价值，而且会泄漏答案。

### 1.2 为什么部分对（`partial`）不给答案

`partial` 落 `is_correct=false`，但展示上归到"小错"：

```
partial → 给评价（"你答对了两条要点，缺 X"），不给参考答案
incorrect → 给答案（参考答案）+ 差在哪
```

理由：`partial` 的语义是"方向对、不全"，告诉他缺什么就够了；把完整答案摆出来等于替他做题。**这条要写进验收**，别让实现者只看 `is_correct` 就分叉。

**所以要按 `verdict` 分叉，不是按 `is_correct`。** `verdict` 要能从判卷结果带到响应里（新增一个可选字段 `judge_verdict`，或从 `judge_reason` 里解析——**我倾向前者，显式**）。

### 1.3 已答过的题（详情页）

`_latest_attempts` / 详情接口回带历史作答时，也要按同一规则：判对的填空/简答不回 `correct_answer`，判错的回。

**否则刷新一下就绕过了**——用户答完看到"评价"，刷新后详情页却给出参考答案。

---

## 2. 第 4 步：判卷输出 `feedback`

### 2.1 判卷 prompt 加一个字段

```json
{"verdict":"correct|partial|incorrect",
 "user_value":"…", "reference_value":"…",
 "covered":[…], "missing":[…],
 "feedback":"按 verdict 分叉的那段话",
 "reason":"内部判定理由（可短）"}
```

`feedback` 的写法（写进 prompt）：

```
verdict = correct
  → 评价式：肯定他答对了哪一点，一句即可。不要重复题干，不要给出参考答案
verdict = partial
  → 评价式：先说他答对了什么，再具体说缺哪条要点。不要给出参考答案
verdict = incorrect
  → 答案式：直接给正确结论（参考答案），再说他错在哪。可以引用他答案里的错误之处
```

**一次调用产出 verdict 与 feedback**，不要判完再调一次。

### 2.2 落库

`judge_reason` 存 `feedback`（加数值核对那一行，照现有做法）。`reason` 只进日志，不进库——它是给排查用的，不是给用户看的。

### 2.3 前端

```
QuizSetQuestion.vue：
  判对/部分对 → 绿色/黄色块，只显示 judge_reason（评价）
  判错        → 红色块：参考答案 + judge_reason（答案式说明）
  判卷失败    → 灰色块 + 「重判」
```

**填空的提交按钮文案**：现在只对简答写「提交并判卷」，填空也会调模型、也会等 10s、也会失败 → 两种题型都写「提交并判卷」。`quiz-set-detail.test.ts` 钉了这段文案，要同批改。

---

## 3. 第 5 步：选择题比选项下标

### 3.1 提交契约

```python
class SubmitAnswerRequest(BaseModel):
    user_answer: str
    time_spent_seconds: int
    # 新字段：选择题传它，其余题型省略
    option_index: int | None = None
```

服务层：

```
option_index 给了 → 校验 0 <= index < len(options)，越界 400
                  → 取 options[index] 作为"用户答案文字"去比 correct_answer
option_index 缺省 → 回退：用 user_answer 走旧的 normalize_answer 比较（旧前端兼容）
```

**`user_answer` 仍必填**：库里那一列 NOT NULL，选择题存 `options[index]` 的文字（而不是 `"1"`）。这样历史记录可读，且旧数据形状一致。

### 3.2 生成时校验（补 Q4 漏的一环）

```
_save_quiz 里，选择题如果 correct_answer 不在 options 里：
  ① 先 normalize_answer 与每个 option 比 —— 处理「原子性 」vs「原子性」这类写法差异
  ② 仍找不到 → **丢弃这道题**，记 quiz_answer_not_in_options，不写库
     由补缺额重跑去补
```

**不许用 `options[0]` 兜底**——那是把"正确答案不在选项里"变成"随机指认第一项是对的"，编造答案。

---

## 4. 要改的代码点

| 位置 | 改什么 |
|---|---|
| `services/quiz_judge_service.py` | prompt 加 `feedback`；`judge_verdict_to_result` 多返回 `feedback` 与 `verdict` |
| `services/quiz_submission_service.py` | 提交响应按 §1.1 分叉；带 `judge_verdict`；选择题走 `option_index` |
| `api/quizzes.py` | `SubmitAnswerRequest` 加 `option_index`；响应加 `judge_verdict` |
| `services/quiz_set_service.py` | 详情回带历史作答时按 §1.3 分叉 |
| `services/quiz_generation_service.py` | `_save_quiz` 校验选择题 `correct_answer ∈ options`，找不到丢弃 |
| `frontend/QuizSetQuestion.vue` | 选择题传下标；三种展示块；填空按钮文案 |
| `frontend/api/quizzes.ts` | 请求/响应类型 |
| `frontend/tests/quiz-set-detail.test.ts` | 文案断言同批改 |

---

## 5. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 选择题给答案与解析 | 提交后 `correct_answer` 与 `explanation` 都非空 |
| 2 | **填空判对不给答案** | `is_correct=true` → `correct_answer is None`、`explanation is None`、`judge_reason` 是评价式 |
| 3 | **填空判错给答案** | `is_correct=false` 且 `verdict=incorrect` → `correct_answer` 非空、`explanation is None` |
| 4 | **partial 不给答案** | `verdict=partial` → `correct_answer is None`、`judge_reason` 含"缺" |
| 5 | 简答同上 | #2–#4 对简答各来一遍 |
| 6 | 判卷失败 | `judge_status=failed` → 三样（answer/explanation/verdict）全 `None`，`judge_reason` 提示可重判 |
| 7 | **刷新不绕过** | 答完刷新详情 → 同一条作答仍按 §1.3 分叉（判对不给答案） |
| 8 | **feedback 分叉** | 同一道题，`verdict=correct` 的 `judge_reason` 不含"参考答案"字样；`verdict=incorrect` 的含 |
| 9 | 选择题传下标 | `option_index=1` → 取 `options[1]` 比，判对 |
| 10 | 下标越界 | `option_index=9` → 400 |
| 11 | **缺省回退** | 只传 `user_answer`（旧前端）→ 走文本比较，结果与改造前一致 |
| 12 | 选择题存可读答案 | 传 `option_index=1` → 库里 `user_answer` 存的是 `options[1]` 的文字，不是 `"1"` |
| 13 | 生成校验：能匹配 | `correct_answer="原子性 "`、options 有 `"原子性"` → 匹配，入库 |
| 14 | **生成校验：真找不到就丢弃** | `correct_answer="四对"`、options 没有 → 这道题不写库，记日志，其余题照常 |
| 15 | 不回归 | 三套全量绿 |

---

## 6. 风险

| 风险 | 处置 |
|---|---|
| **判对时用户看不到参考答案会疑惑** | 这是用户明确定的行为（"正确的给出评价"）。若上线后反馈想确认答案，加一个「看参考答案」按钮，不改默认 |
| `partial` 归到"小错"是人为分档 | 验收 #4 钉住。若模型经常给 partial，要回头看 prompt 的第 7 条 |
| 详情页与提交页口径不一致 | 验收 #7 钉住"刷新不绕过" |
| 旧前端传 `user_answer` 文字 | 回退分支保留，验收 #11 钉住 |
| 丢弃选择题会让套卡少一道 | 补缺额会重跑；记日志统计发生率，持续高说明生成 prompt 需要改 |
| `judge_verdict` 是新响应字段 | 老前端忽略未知字段，无影响 |

---

## 7. 不做

- **异步判卷**（第 3 步，另开一单）
- 分数、把握值（已定只看对错，`judge_confidence` 已删）
- 坏题报告入口（观察项）
- 草稿保存
- 多选题、图片题
