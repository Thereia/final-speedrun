<script setup lang="ts">
import { computed, ref } from 'vue'
import type { QuizKind, QuizSetQuestion } from '../api/quiz-sets'
import { regradeQuizAnswer, submitQuizAnswer } from '../api/quizzes'
import type { JudgeStatus, JudgeVerdict, QuizType } from '../api/quizzes'
import { difficultyLabel, quizKindLabel } from '../lib/quiz-labels'
import { questionSourceText } from '../lib/exam-import'

/**
 * 套卡里的一道题：题干 + 作答控件 + 结果。
 *
 * 状态留在组件自己身上（答案、是否在提交、上次结果），所以「再答一次」只是清自己，
 * 题目列表的其他题不受影响。统计刷新交给父页面（它才有整份详情）。
 *
 * 上次结果的**初值来自详情带回的 `question.latest_attempt`**：不这样刷新页面就
 * 会退回答题表单（先前只在内存里，刷新即丢），库里明明有记录。之后由提交返回覆盖。
 *
 * 作答控件按 `question.quiz_type` 分支（spec-q4 §6.1），不再按有没有选项猜：
 * 填空与简答都是 `options = null`，猜出来两者一模一样。
 *
 * `quizType` 由父页面按套卡的 source 推出来：合表后题目没有类型列，
 * 老 submit 接口的 `quiz_type` 参数仍要传（§4：保留兼容）。
 *
 * ## 判完才给什么（Q5b §1.1）
 *
 * 结果面板三块内容各自按 verdict 分叉：
 *
 * - 结论行：答对了 / 部分正确（黄）/ 答错了 / 判卷失败（灰）
 * - 评价（`judge_reason`）：三档都给，partial 里带「缺哪条要点」
 * - 参考答案：**只有拿到值才渲染**——选择题永远有，填空 / 简答只有判错才有。
 *   判对时那对 `<dt>标准答案</dt>` 整行不出现，不摆占位。
 * - 解析：只有选择题有（填空的 explanation 是出题时的评分要点，后端也不给）。
 */
const props = defineProps<{
  question: QuizSetQuestion
  /** 这套卡的 id：重判端点挂在套卡下面（`/quiz-sets/{set}/quizzes/{qid}/regrade`） */
  setId: string
  notebookId: string
  quizType: QuizType
  /** 第几题（从 1 开始），只用于显示 */
  index: number
  /**
   * 这题对应的知识点短语（由页面按 `knowledge_point_id` 查好传进来）。
   * null 就是没有：题目照旧显示，不多一行灰字。
   */
  knowledgePoint?: string | null
}>()

const emit = defineEmits<{ answered: [] }>()

/**
 * 结果面板要的字段：提交响应、重判响应、详情里的 latest_attempt 是同一批值，
 * 在这里收敛成一种形状。模板只认 `judge_status` / `judge_verdict`——「判卷失败」、
 * 「部分正确」与「答错了」是三个状态，颜色和下一步都不一样。
 */
type AnswerView = {
  is_correct: boolean | null
  judge_status: JudgeStatus
  judge_verdict: JudgeVerdict | null
  judge_reason: string | null
  /** 参考答案：null = 后端不给（判对 / partial / 判卷失败） */
  correct_answer: string | null
  user_answer: string
  attempt_number: number
  /** 解析：提交响应直接带，刷新后从详情的 `question.explanation` 拿（只有选择题有） */
  explanation: string | null
}

/**
 * 「这次判卷有没有结论」的唯一定义。
 *
 * 老后端没有 `judge_status`：只有明确的对/错才算判完，`is_correct` 是 NULL 一律当
 * 没判出来。把 NULL 画成红色「答错了」等于替后端报一个不存在的错误——统计那边
 * （`stats.unjudged`）也是把这种题既不算对也不算错。
 */
function judgeStatusOf(raw: {
  is_correct?: boolean | null
  judge_status?: JudgeStatus | null
}): JudgeStatus {
  if (raw.judge_status === 'done' || raw.judge_status === 'failed') {
    return raw.judge_status
  }
  return typeof raw.is_correct === 'boolean' ? 'done' : 'failed'
}

/**
 * 三档的兜底：老后端没有 `judge_verdict` 时按 `is_correct` 推两档。
 * `partial` 推不出来（它落 `false`），所以它只有真拿到 verdict 才认得出来。
 */
function judgeVerdictOf(raw: {
  is_correct?: boolean | null
  judge_verdict?: JudgeVerdict | null
}): JudgeVerdict | null {
  if (raw.judge_verdict === 'correct' || raw.judge_verdict === 'partial') {
    return raw.judge_verdict
  }
  if (raw.judge_verdict === 'incorrect') {
    return 'incorrect'
  }
  return typeof raw.is_correct === 'boolean' ? (raw.is_correct ? 'correct' : 'incorrect') : null
}

const answer = ref('')
const submitting = ref(false)
/** 重判进行中：按钮置灰显示「判卷中…」，防连点（后端 409 会拦，但别主动撞上去） */
const regrading = ref(false)
const error = ref<string | null>(null)
/**
 * 只在挂载时读一次 latest_attempt：题目对象在父页面静默刷新时会换新实例，
 * 若跟着 prop 变化走，「再答一次」刚回到表单就会被上一次的结果顶掉。
 */
const result = ref<AnswerView | null>(
  props.question.latest_attempt
    ? {
        is_correct: props.question.latest_attempt.is_correct,
        judge_status: judgeStatusOf(props.question.latest_attempt),
        judge_verdict: judgeVerdictOf(props.question.latest_attempt),
        judge_reason: props.question.latest_attempt.judge_reason ?? null,
        correct_answer: props.question.latest_attempt.correct_answer ?? null,
        user_answer: props.question.latest_attempt.user_answer,
        attempt_number: props.question.latest_attempt.attempt_number,
        // 刷新后解析不在 latest_attempt 里（那是答题记录），在题目自己身上
        explanation: props.question.explanation ?? null,
      }
    : null,
)

/** 开始作答时刻：后端要 time_spent_seconds，只能在前端按时间差算 */
let startedAt = Date.now()

/** 选项可能是 null（填空 / 简答题）：收敛成空数组，模板里永远能 v-for */
const options = computed(() => props.question.options ?? [])
/** 出处那一行（三级回退，判定在 lib/exam-import.ts）；没有就什么都不显示 */
const sourceText = computed(() => questionSourceText(props.question))

/**
 * 用哪种作答控件，只看 `quiz_type`。两处兜底都在这一处边界上做完：
 *
 * - 后端没给题型（老后端）或给了没见过的值 → 退回旧推断「有选项 = 选择题」，
 *   一个坏字段不至于让整页题目都没法做（见 toQuestion）；
 * - 声明成选择题却没有选项 → 同样退回填空：给一个点不动的空表单比猜错更糟。
 */
const kind = computed<QuizKind>(() => {
  const declared = props.question.quiz_type
  if (declared === 'short_answer' || declared === 'fill_blank') {
    return declared
  }
  return options.value.length > 0 ? 'single_choice' : 'fill_blank'
})

/**
 * 选择题点的是第几项：后端按它取 `options[index]` 判（Q5b §4.1）。
 *
 * `answer` 里存的是选项原文（老后端拿它做文本比较仍然对），下标在提交时从它反推——
 * 选项都是这个数组里的项，`indexOf` 拿得到。找不到（理论上不该发生）就不传下标，
 * 让后端走文本比较的回退分支，而不是猜一个 0。
 */
const pickedIndex = computed(() => {
  if (kind.value !== 'single_choice') {
    return null
  }
  const index = options.value.indexOf(answer.value)
  return index >= 0 ? index : null
})

/** 填空与简答都要调模型判卷（同步，最长 10s），按钮文案把这一步说清楚 */
const submitText = computed(() => {
  if (submitting.value) {
    return '提交中…'
  }
  return kind.value === 'single_choice' ? '提交答案' : '提交并判卷'
})

/**
 * 结果面板的结论行：四态。灰色「判卷失败」既不是对也不是错；黄色「部分正确」是
 * 三档里的 partial——它落 `is_correct = false`，但画成红色会让用户以为全错。
 */
const verdict = computed<{
  text: string
  tone: 'right' | 'wrong' | 'partial' | 'pending'
} | null>(() => {
  const view = result.value
  if (!view) {
    return null
  }
  if (view.judge_status === 'failed') {
    return { text: '判卷失败', tone: 'pending' }
  }
  if (view.judge_verdict === 'partial') {
    return { text: '◐ 部分正确', tone: 'partial' }
  }
  return view.is_correct
    ? { text: '✓ 答对了', tone: 'right' }
    : { text: '✗ 答错了', tone: 'wrong' }
})

/**
 * 能不能重判：判卷失败当然能；**部分正确也能**（Q5b §3.1）——那是「没答全」，
 * 用户想再答一次让模型重判，后端的准入条件已经放开到 `failed OR partial`。
 * 判对 / 判错不给按钮：答案该给的已经给了，后端也会 409。
 */
const canRegrade = computed(
  () => result.value?.judge_status === 'failed' || result.value?.judge_verdict === 'partial',
)

const canSubmit = computed(() => !submitting.value && answer.value.trim().length > 0)

function messageOf(err: unknown, fallback: string): string {
  return err instanceof Error && err.message ? err.message : fallback
}

async function submit(): Promise<void> {
  if (!canSubmit.value) {
    return
  }
  submitting.value = true
  error.value = null
  try {
    const submitted = await submitQuizAnswer(props.notebookId, props.question.id, {
      quizType: props.quizType,
      answer: answer.value.trim(),
      timeSpentSeconds: Math.max(1, Math.round((Date.now() - startedAt) / 1000)),
      // 选择题带上下标（没有就是 undefined，整个字段不发）
      optionIndex: pickedIndex.value ?? undefined,
    })
    result.value = {
      is_correct: submitted.is_correct,
      judge_status: judgeStatusOf(submitted),
      judge_verdict: judgeVerdictOf(submitted),
      judge_reason: submitted.judge_reason ?? null,
      correct_answer: submitted.correct_answer ?? null,
      user_answer: submitted.user_answer,
      attempt_number: submitted.attempt_number,
      explanation: submitted.quiz?.explanation ?? null,
    }
    // 答过一次，这套的「已做 / 正确率」就变了：让页面重新拉一次详情
    emit('answered')
  } catch (err) {
    error.value = messageOf(err, '提交答案失败，请重试')
  } finally {
    submitting.value = false
  }
}

/**
 * 重判（spec-q4 §4.4 / Q5b §3.1）：判卷失败或部分正确的那题再调一次模型，结果直接
 * 盖回面板。响应里带 `correct_answer` 与 `judge_verdict`（Q5b）：重判成判错时
 * 参考答案必须画出来，否则「failed → incorrect」这条路什么都看不到。
 *
 * 409 = 已判完或正在判卷：那句话必须原样给用户看，静默吞掉会让人以为按钮没反应。
 */
async function regrade(): Promise<void> {
  if (regrading.value || !result.value) {
    return
  }
  regrading.value = true
  error.value = null
  try {
    const updated = await regradeQuizAnswer(props.setId, props.question.id)
    if (result.value) {
      result.value = {
        ...result.value,
        is_correct: updated.is_correct,
        judge_status: judgeStatusOf(updated),
        judge_verdict: judgeVerdictOf(updated),
        judge_reason: updated.judge_reason ?? null,
        correct_answer: updated.correct_answer ?? null,
      }
    }
    // 判出结论后「未判」的题数与正确率都变了：让页面重新拉一次详情
    emit('answered')
  } catch (err) {
    error.value = messageOf(err, '重判失败，请重试')
  } finally {
    regrading.value = false
  }
}

/** 再答一次：清掉上次结果并重新计时（后端按每题累加 attempt_number） */
function retry(): void {
  answer.value = ''
  result.value = null
  error.value = null
  startedAt = Date.now()
}
</script>

<template>
  <article class="quiz-set-question">
    <header class="quiz-set-question__head">
      <span class="quiz-set-question__index">第 {{ index }} 题</span>
      <!-- 一套 5 题全挂「未标注」是噪音：没有难度就不渲染这一格（§5.4） -->
      <span v-if="question.difficulty" class="quiz-set-question__tag">{{
        difficultyLabel(question.difficulty)
      }}</span>
      <span class="quiz-set-question__tag" data-quiz-type>{{ quizKindLabel(kind) }}</span>
      <!-- 这一题考的是哪个知识点：小字，缺了就不显示（老套卡没有） -->
      <span v-if="props.knowledgePoint" class="quiz-set-question__kp">
        {{ props.knowledgePoint }}
      </span>
      <!-- 出处（P2 §7）：按题出题的卷显示「来自第 3 题（第 2 问）」，按页的退回页码 -->
      <span v-if="sourceText" class="quiz-set-question__source">{{ sourceText }}</span>
    </header>

    <p class="quiz-set-question__text">{{ question.question }}</p>

    <div v-if="!result" class="quiz-set-question__form">
      <template v-if="kind === 'single_choice'">
        <button
          v-for="option in options"
          :key="option"
          type="button"
          class="quiz-set-question__option"
          :class="{ 'quiz-set-question__option--on': answer === option }"
          :aria-pressed="answer === option"
          @click="answer = option"
        >
          {{ option }}
        </button>
      </template>
      <!-- 填空是单行：答案是一个词/短语，给个多行框只会让人以为要多写 -->
      <input
        v-else-if="kind === 'fill_blank'"
        v-model="answer"
        type="text"
        class="quiz-set-question__input"
        placeholder="写下你的答案"
        aria-label="你的答案"
      />
      <!-- 简答：4 行（多数要点式答案刚好写开），提交即判卷 -->
      <textarea
        v-else
        v-model="answer"
        class="quiz-set-question__input"
        rows="4"
        placeholder="写下你的答案，提交后由 AI 判卷"
        aria-label="你的答案"
      />

      <button
        type="button"
        class="quiz-set-question__submit"
        :disabled="!canSubmit"
        @click="submit"
      >
        {{ submitText }}
      </button>
    </div>

    <div v-else class="quiz-set-question__result">
      <p
        class="quiz-set-question__verdict"
        :class="`quiz-set-question__verdict--${verdict?.tone}`"
      >
        {{ verdict?.text }}
      </p>
      <!-- 判卷理由原样显示：部分正确时它带「命中 2/3 条要点，缺：…」，改写就是抹掉信息 -->
      <p v-if="result.judge_reason" class="quiz-set-question__reason">
        {{ result.judge_reason }}
      </p>
      <!-- 重判：判卷失败能重判；部分正确也能（后端准入已放开到 failed OR partial）。
           判对 / 判错不给按钮——答案该给的已经给了，后端也会 409 -->
      <button
        v-if="canRegrade"
        type="button"
        class="quiz-set-question__regrade"
        :disabled="regrading"
        @click="regrade"
      >
        {{ regrading ? '判卷中…' : '重判' }}
      </button>
      <dl class="quiz-set-question__facts">
        <!-- 参考答案只在拿到值时才渲染（Q5b §1.1）：判对 / partial / 判卷失败时后端
             给的是 null，这一对 dt/dd 整行不出现，不摆一个空白占位 -->
        <template v-if="result.correct_answer">
          <dt>标准答案</dt>
          <dd class="quiz-set-question__correct">{{ result.correct_answer }}</dd>
        </template>
        <dt>你的答案</dt>
        <dd>{{ result.user_answer }}</dd>
        <dt>作答次数</dt>
        <dd class="quiz-set-question__attempt">第 {{ result.attempt_number }} 次</dd>
        <!-- 解析：只有选择题有（填空的 explanation 是出题时的评分要点）；空就不渲染 -->
        <template v-if="result.explanation">
          <dt>解析</dt>
          <dd class="quiz-set-question__explanation">{{ result.explanation }}</dd>
        </template>
      </dl>
      <button type="button" class="quiz-set-question__again" @click="retry">再答一次</button>
    </div>

    <!-- 报错挂在表单与结果面板之外：提交失败与重判失败共用这一行 -->
    <p v-if="error" class="quiz-set-question__error" role="alert">{{ error }}</p>
  </article>
</template>

<style scoped>
.quiz-set-question {
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
}

.quiz-set-question__head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  margin-bottom: 8px;
}

.quiz-set-question__index {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  font-weight: 600;
}

.quiz-set-question__tag {
  padding: 0 5px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  color: var(--color-text-muted);
  font-size: 11px;
  line-height: 1.55;
}

/* 知识点短语：比标签还轻一档，只在扫题时提供「这题考点」的定位 */
.quiz-set-question__kp {
  color: var(--color-text-faint);
  font-size: 11px;
}

/* 出处与知识点区分开：一个是「考什么」，一个是「出自哪一道题」 */
.quiz-set-question__source {
  color: var(--color-text-faint);
  font-size: 11px;
  opacity: 0.85;
}

.quiz-set-question__text {
  margin: 0 0 12px;
  font-size: var(--font-size-body);
  line-height: var(--line-height-body);
  white-space: pre-wrap;
}

.quiz-set-question__form {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.quiz-set-question__option {
  padding: 9px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
  text-align: left;
}

.quiz-set-question__option:hover {
  border-color: var(--color-accent);
}

.quiz-set-question__option--on {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
  font-weight: 600;
}

.quiz-set-question__input {
  width: 100%;
  padding: 9px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
  resize: vertical;
}

.quiz-set-question__input:focus {
  border-color: var(--color-accent);
  outline: none;
}

.quiz-set-question__error {
  margin: 8px 0 0;
  color: var(--color-danger);
  font-size: var(--font-size-aux);
}

.quiz-set-question__submit {
  align-self: flex-start;
  margin-top: 2px;
  padding: 7px 16px;
  border: 0;
  border-radius: var(--radius-sm);
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.quiz-set-question__submit:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.quiz-set-question__submit:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

.quiz-set-question__verdict {
  margin: 0 0 10px;
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.quiz-set-question__verdict--right {
  color: var(--color-success);
}

.quiz-set-question__verdict--wrong {
  color: var(--color-danger);
}

/* 部分正确（partial）：三档里的中间档，落 is_correct=false 但画成红色会让用户以为全错 */
.quiz-set-question__verdict--partial {
  color: var(--color-warning);
}

/* 判卷失败：不是对也不是错，用灰的。红色会让人以为「我答错了」 */
.quiz-set-question__verdict--pending {
  color: var(--color-text-muted);
}

/* 判卷理由（部分正确时是「命中 2/3 条要点，缺：…」）：原文照排 */
.quiz-set-question__reason {
  margin: 0 0 10px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  line-height: 1.6;
  white-space: pre-wrap;
}

.quiz-set-question__regrade {
  margin-bottom: 12px;
  padding: 6px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.quiz-set-question__regrade:hover:not(:disabled) {
  border-color: var(--color-accent);
  color: var(--color-text);
}

.quiz-set-question__regrade:disabled {
  cursor: not-allowed;
  opacity: 0.55;
}

.quiz-set-question__facts {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  gap: 6px 10px;
  margin: 0;
  font-size: var(--font-size-ui);
}

.quiz-set-question__facts dt {
  color: var(--color-text-muted);
}

.quiz-set-question__facts dd {
  margin: 0;
  word-break: break-word;
}

.quiz-set-question__correct {
  color: var(--color-success);
}

.quiz-set-question__again {
  margin-top: 12px;
  padding: 6px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.quiz-set-question__again:hover {
  color: var(--color-text);
}

@media (pointer: coarse) {
  .quiz-set-question__option,
  .quiz-set-question__submit,
  .quiz-set-question__regrade,
  .quiz-set-question__again {
    min-height: 44px;
  }
}
</style>
