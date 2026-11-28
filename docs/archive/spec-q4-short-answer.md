# Q4 施工单：简答题 + 提交后自动判卷

> 2026-11-28。迁移 **030**（一列）。上游：Q3 已合并。
> Q1 施工单把「简答 + AI 判卷」整块留给这一单（当时原话：异步判卷要新表、新队列、新失败面）。

---

## 0. 一句话

**放行 `short_answer` 题型**，提交后**同步**调模型判卷，判不了就落 `failed` 让用户重判。

### 0.1 三个关键决定（都已核过代码）

| 决定 | 内容 | 理由 |
|---|---|---|
| **要加一列** | `quizzes.quiz_type` | 现在**没有题型列**，前端靠 `options.length > 0` 猜：「有选项 = 选择题，否则填空」。填空和简答都无选项 → **猜不出来** |
| **判卷走同步** | 提交请求里调模型，预算 10s | 异步要新队列 + 补判扫描 + 前端轮询，五个失败面。同步只有一条路径：成功或 `failed`。Q1 当初写"异步"是因为它以为要重做整套提交链路，实际上 `deadline_at` 把长任务契约的约束都吃掉了 |
| **不做草稿** | 简答的草稿保存不在本单 | 用户只要「简答 + 自动判卷」两件。草稿要新表，排后面 |

---

## 1. 现状（读代码核实过）

```
quizzes 列：id / set_id / slot / question / correct_answer / options / difficulty
            / explanation / source_chunk_ids / source_pages / source_file_id
            / knowledge_point_id / created_at / updated_at
            ← 没有 quiz_type
```

```
题型只在 quiz_sets.quiz_types（"这套允许哪些"）里
每道题实际是什么题型没存 —— worker 按 slot % len(allowed) 算出来的，算完就丢
```

```
QUIZ_TYPES_RESERVED = ("short_answer",)   ← api 与 service 各一份
含它 → 400「暂不支持简答题」
```

```
判卷：submit_answer 里一句
      normalize_answer(user) == normalize_answer(correct)
      → is_correct: bool
      judge_status 恒写 'done'，pending / failed 两个状态从没被写过
```

---

## 2. 迁移 030：`quizzes.quiz_type`

```sql
ALTER TABLE quizzes
  ADD COLUMN IF NOT EXISTS quiz_type varchar(20);

-- 回填只用「有没有选项」，**不许用 slot % len(quiz_types)**
UPDATE quizzes
   SET quiz_type = CASE WHEN options IS NOT NULL AND jsonb_array_length(options) > 0
                        THEN 'single_choice' ELSE 'fill_blank' END
 WHERE quiz_type IS NULL;

-- 回填跑完再加约束（顺序反了会 23502）
ALTER TABLE quizzes ALTER COLUMN quiz_type SET NOT NULL;
```

**为什么不能用 `slot % len(quiz_types)` 回填（这是本单最容易写错的一处）**：

```
022 之前没有 quiz_types 列，题型是模型自己挑的
022 给老套卡补的 DEFAULT ["single_choice","fill_blank"] 是「两种都允许」的意思
                                    ↑ 不是「按 slot 轮转」
于是：slot=1 的那道题如果模型出成了选择题（options 有值）
      按 1 % 2 = 1 会写成 fill_blank —— 数据直接错
```

**老行只有两种可能性**（`short_answer` 历史上不存在）：有 options 的是选择、没有的是填空。**`options` 有无就是无损且唯一正确的判据。**

另外 `quiz_types` 是 JSONB，`s.quiz_types[idx]` 这种方括号下标返回带双引号的 jsonb，写进 `varchar(20)` 会变成 `"single_choice"`（带引号）；要用 `->>`。但既然这条回填整个删掉，这个坑不用踩。

可重复执行（`IF NOT EXISTS` + 只补 NULL）。

`models.py` 同步加 `quiz_type = Column(String(20), nullable=False)`。

**同时要改 `models.py:426` 那条注释**——它现在写着「题型不落列、从 options 有无就能推出来，落一列就是第二份真相」。Q4 之后这句话是假的（`fill_blank` 和 `short_answer` 都是 `options IS NULL`），不改的话以后有人会照着它把列删回去。

**为什么不在读时推导**：`slot % len(quiz_types)` 依赖"这套的题型列表从没改过"。`duplicate`（重练）会照抄两者，目前成立；但这是隐式耦合，加一列显式写死更稳，而且界面要靠它渲染输入控件。

---

## 3. 题型放行

### 3.1 三处改动

| 位置 | 改什么 |
|---|---|
| `api/quiz_sets.py:69` | `QUIZ_TYPES_RESERVED = ()`（清空） |
| `services/quiz_set_service.py:105` | 同上 |
| `services/quiz_set_service.py:118`、`:810` | 删掉"含 short_answer → 400"那条判定与注释 |
| `normalize_quiz_types` | `QUIZ_TYPES` 元组加上 `"short_answer"` |

### 3.2 生成侧

出题 prompt 要加简答分支：

```
- 选择题：给 4 个选项，options 是数组
- 填空题：不给选项，options = null，答案是短的词/短语
- 简答题：不给选项，options = null，correct_answer 写成「要点式参考答案」
          （3–5 条要点，每条一行），解析里写「评分要点」
```

**简答题的 `correct_answer` 必须是要点式**，否则判卷没有可比对象。

### 3.3 `_save_quiz` 要写 `quiz_type`

现在 INSERT 的显式列清单里没有它，要加。worker 里已经算出了 `quiz_type`，直接传下去。

---

## 4. 判卷

### 4.1 什么时候判，以及事务边界

```
选择题 / 填空题 → 不变（normalize_answer 文本比较，同步，judge_status='done'）
简答题         → 调模型（见 §4.2），预算 10s
```

**判断依据用 `quizzes.quiz_type`，不再猜 `options` 是否为空。**

### 4.1b 判卷调用必须在事务外（两个短事务）

```
事务 1：写 user_quiz_history 行，judge_status='pending'、is_correct=NULL → 提交
事务外：调模型（最长 10s，全程不持有连接/事务）
事务 2：UPDATE ... SET is_correct=..., judge_reason=..., judge_status='done'
        WHERE id=:id AND judge_status='pending'
        （结果与完成标记同一个事务——契约 3）
```

**不能把模型调用包在事务里**：10s 全程占一条连接 + 一个事务，并发一上来就吃光连接池。这是 R1 拆掉的那个坑。

**这个结构让"以后改异步"变成一行改动**：`await judge(...)` 换成 `create_task(judge(...))`，其余不变。所以同步不是死路。

### 4.2 判卷 prompt（要点覆盖式）

```
你是阅卷老师。下面是一道简答题、它的参考答案要点，以及学生的答案。

【题目】
{question}

【参考答案要点】
{correct_answer}

【学生答案】
{user_answer}

判定规则：
1. 逐条核对参考答案的要点，学生答案必须**语义覆盖**才算命中；同义表述算命中，错别字不算错
2. 学生答了要点之外但正确的内容：不加分，也不扣分
3. 学生答了错误的内容：即使覆盖了部分要点，也判 incorrect
4. 只说"对的"/"同上"这类空话、没有实质内容 → incorrect
5. 不要因为篇幅短就判错；要点覆盖就行

【两个例子】
- 学生答案：「产生式右部两个候选中，FIRST 集有交集」→ correct（覆盖「公共左因子」要点）
- 学生答案：「不会」/「对的」/「上面说过了」→ incorrect（无实质内容）

只输出 JSON，不要解释：
{"verdict":"correct|partial|incorrect",
 "covered":["命中的要点"],
 "missing":["没命中的要点"],
 "reason":"一句话说明判定理由（给学生看的）"}
```

### 4.3 三档怎么落到 `is_correct`

```
verdict = "correct"    → is_correct = true
verdict = "partial"    → is_correct = false，judge_reason 里写「部分正确：命中 X/Y 条要点，缺：…」
verdict = "incorrect"  → is_correct = false
```

**`is_correct` 保持 bool**（统计口径不变，只认 `judge_status='done'`）。`partial` 的信息放在 `judge_reason` 里，用户看得到。

`judge_confidence` 暂不填（这一版模型只给 verdict 与理由）。留 `NULL`。

### 4.4 失败与重判

| 情况 | 处理 |
|---|---|
| 模型返回坏 JSON | 重试 1 次；仍坏 → `judge_status='failed'`，`is_correct=NULL` |
| 超预算 / 429 / 5xx | 同上 |
| 落库失败 | 整个提交回滚（与现在同一事务口径） |

**`failed` 的行不计入统计**（`WHERE judge_status='done'` 已经这么写了，不用改）。

**重判入口**：`POST /api/quiz-sets/{set_id}/quizzes/{quiz_id}/regrade`

**必须 claim-first，不能"先调模型再改状态"**：

```
① UPDATE ... SET judge_status='pending'
     WHERE id=:id AND judge_status IN ('failed','pending')
   rowcount = 0 → 立即 409「已判完或正在判」，**不调模型**
② 拿到 claim 才调模型（10s）
③ 第二事务回写结果
```

反例：如果先调模型再 UPDATE，两个并发重判会**各调一次模型**（双倍成本），409 还要等 10s 才返回。

### 4.5 提交响应要能表达"待判"

现在响应里有 `is_correct: bool`。简答失败时它是 `NULL`，所以响应模型要改成 `bool | None`，并加 `judge_status`：

```
{"is_correct": null, "judge_status": "failed", "correct_answer": "...",
 "judge_reason": "判卷失败，可点重判", ...}
```

---

## 5. 统计口径（SQL 不改，但界面必须标「N 题未判」）

```
所有正确率统计只认 judge_status = 'done' 的行
failed / pending 不计入分母
```

这条 SQL 早就在了（`quiz_set_service.py:1282`、`quiz_submission_service.py:240`），**Q4 不动它**。

**但有个会误导用户的后果必须处理**：

```
答了 5 题、3 题判卷失败
界面显示「正确率 2/2 = 100%」
用户读到的却是「我答了 5 题，全对」
```

→ 所有显示聚合正确率的地方（套卡列表、套卡详情、知识点掌握度）都要加**「N 题未判」**，或者把分母显式写成「已判题数」。**这是必改项，不是可选项。**

---

## 6. 界面

### 6.1 做题页（`QuizSetQuestion.vue`）

```
现在：options.length > 0 ? 选择题 : 填空（textarea）
改成：用 quiz.quiz_type 分支
      single_choice → 选项按钮
      fill_blank    → 单行 input
      short_answer  → 多行 textarea（高度 4 行）+ 提交按钮文案「提交并判卷」
```

### 6.2 判卷结果显示

```
done + correct    → 绿色「答对了」+ 参考答案（要点式）+ 解析
done + incorrect  → 红色「不对」+ 参考答案 + 解析
                    judge_reason 里带「部分正确：命中 2/3 条要点，缺：…」时原样显示
failed            → 灰色「判卷失败」+「重判」按钮
```

**简答题的解析只在作答后给**（与现有规则一致）。

### 6.3 生成表单

「简答题」前的置灰去掉，标题里的「Q2 未开放」删掉。

---

## 7. 验收

| # | 用例 | 断言 |
|---|---|---|
| 1 | 建卡允许简答 | `quiz_types=["single_choice","short_answer"]` → 成功，不再 400 |
| 2 | 题型写进库 | 出的题 `quiz_type` 非空，且与 `slot % len(allowed)` 一致 |
| 3 | 迁移 030 幂等 | 连跑两次无报错；老行全部有 `quiz_type`；`NOT NULL` 生效 |
| 4 | **回填按 options 判，不按 slot** | 造一条「022 前风格」的老行：`options` 有值、`slot=1`、套卡 `quiz_types=["single_choice","fill_blank"]` → 回填后 `quiz_type='single_choice'`（按 slot%len 会错成 `fill_blank`） |
| 5 | 简答生成 | 简答题 `options IS NULL`、`correct_answer` 是**多行要点式**（含换行） |
| 6 | 简答判对 | 答案覆盖全部要点 → `is_correct=true`、`judge_status='done'` |
| 7 | 简答判错 | 答案含错误内容 → `false` |
| 8 | 部分正确 | 覆盖一半 → `is_correct=false`、`judge_reason` 含「部分正确」与缺失要点 |
| 9 | 空话判错 | 答「对的」→ `false` |
| 10 | 判卷失败 | 模型抛异常 / **超时** / **429** → `judge_status='failed'`、`is_correct IS NULL`、提交仍返回 200 |
| 11 | 坏 JSON 重试 | 第一次返回非 JSON、第二次正常 → `done`，模型被调 2 次 |
| 12a | 重判幂等 | 对 `failed` 行重判成功；对 `done` 行重判 → 409 |
| 12b | **并发重判** | 两个请求同时重判同一行 → 只有一个拿到 claim、**模型只被调 1 次**，另一个立即 409 |
| 16 | **聚合标未判** | 5 答 3 failed → 界面显示「正确率 2/2」时同时显示「3 题未判」 |
| 13 | 统计分母 | 一题 done + 一题 failed → 套卡正确率分母 = 1（不是 2） |
| 14 | 选择/填空不回归 | 文本比较口径一字未变，`quiz_type` 正确 |
| 15 | **判卷在事务外** | 判卷期间另一条连接能读到 `judge_status='pending'` 的行（不被长事务挡住） |

---

## 8. 风险

| 风险 | 处置 |
|---|---|
| **判卷模型太宽松** | prompt 写死 4 条规则（要点覆盖、空话判错、错误内容一票否决、不因篇幅短判错）。验收 #9 用「对的」钉住 |
| **判卷太严** | 同义表述算命中、错别字不算错，写进 prompt |
| **用户瞎写也判对** | 这是 LLM 判卷的固有限制。缓解：`judge_reason` 必须给出"命中了哪几条"，用户自己能看出荒谬 |
| 同步判卷拖慢提交 | 预算 10s；超时落 `failed`，用户点重判。**不做异步**（见 §0.1） |
| 成本 | 每道简答题一次调用。一套 10 题全是简答 = 10 次。接受，不做上限 |
| 判卷结果不可复现 | 同一答案两次判可能不同。**接受**，`failed` 可重判 |
| **`partial` 与全错在 Q3 的 `weak` 里同权** | `is_correct=false` 让「命中 2/3」和「写不出」算一样弱。今天没有消费者，属未来能力损失。**在 Q3 的 `compute_weak` 上方写一条注释**，别让下一单当 bug 来修 |
| 判卷宽松 | LLM 判卷的固有毛病；prompt 给了一正一反两个 few-shot |

---

## 9. 不做

- **草稿保存**（要新表）
- **异步判卷 + 队列 + 补判扫描**（见 §0.1，同步够用）
- **`partial` 单独存列**（塞进 `judge_reason`）
- **判卷的 `judge_confidence`**（模型这一版不给）
- **坏题报告入口**（另排一单，也要迁移）
- **多模态判卷**（手写公式、图）——要图片输入，另排

---

## 10. 要改的文件（提示，不是清单）

```
backend/migrations/030_quiz_type.py          新增
backend/storage/models.py                    quizzes 加一列
backend/api/quiz_sets.py                     QUIZ_TYPES_RESERVED 清空
backend/services/quiz_set_service.py         同上 + QUIZ_TYPES 加 short_answer + 删 400
backend/services/quiz_generation_service.py  生成 prompt 加简答分支 + _save_quiz 写 quiz_type
backend/services/quiz_submission_service.py  判卷分支 + failed 落库 + 提交响应加 judge_status
backend/services/quiz_judge_service.py       新增：判卷模型调用（或并在 submission 里）
backend/api/quiz_sets.py                     新增 regrade 端点
frontend/src/components/QuizSetQuestion.vue  按 quiz_type 分支 + 判卷结果显示
frontend/src/components/ArtifactRail/QuizGenerateDialog.vue  简答选项放开
frontend/src/api/quiz-sets.ts                类型加 quiz_type / judge_status
```
