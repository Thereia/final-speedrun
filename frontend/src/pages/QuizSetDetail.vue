<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { getQuizSet, quizTypeOf, renameQuizSet } from '../api/quiz-sets'
import type { QuizSetDetail, QuizSetKnowledgePoint, QuizSetStatus } from '../api/quiz-sets'
import QuizSetQuestion from '../components/QuizSetQuestion.vue'
import TextInputDialog from '../components/ui/TextInputDialog.vue'
import { failureTextOf, formatSetTime, progressTextOf } from '../lib/quiz-set-cards'
import { referenceQuestionsText } from '../lib/exam-import'
import { difficultyLabel } from '../lib/quiz-labels'
import { QUIZ_SET_POLL_INTERVAL_MS } from '../stores/quizSets'

/**
 * 试题集页（`/quiz-sets/:id`）：标题（可改）+ 这套的统计 + 逐题作答。
 *
 * 数据只有一份：`GET /api/quiz-sets/{id}`（§5.2）。
 * 题数 / 已做 / 正确率都来自返回里的 stats，不在前端另算——
 * 前端算一遍就会出现「刷新前后数字不一样」。
 */
const props = defineProps<{ id: string }>()

// 单测与独立打开时可能没装路由：返回工作台是增强，不该让整页挂掉
const router = useRouter()

const quizSet = ref<QuizSetDetail | null>(null)
const isLoading = ref(false)
const loadError = ref<string | null>(null)
const actionError = ref<string | null>(null)
const renameOpen = ref(false)

/** §3：只有这两种状态能做题 */
const ANSWERABLE: readonly QuizSetStatus[] = ['completed', 'partial']

const canAnswer = computed(() => Boolean(quizSet.value && ANSWERABLE.includes(quizSet.value.status)))
const quizType = computed(() =>
  quizSet.value ? quizTypeOf(quizSet.value.source) : 'material_quiz',
)

/** 正确率取整到一位小数：0.667 → 66.7%，与做题历史页的写法一致 */
const accuracyText = computed(() => {
  const accuracy = quizSet.value?.stats.accuracy ?? 0
  return `${(accuracy * 100).toFixed(1)}%`
})

/**
 * 还没判出结论的题数（spec-q4 §5）。
 *
 * 这些题**不进**正确率的分子分母，所以光看「正确率 2/2 = 100%」会读成「我全对了」，
 * 而真相是另外 3 题根本没判出来。必须把这句话摆在统计旁边。
 *
 * Q5c 起它只数「failed 或滞留 pending」——正在判的那几题另有 `judging` 一格：
 * 合成一个数的话，每次提交都会把正常在飞的那 2–10 秒闪成一次未判警报。
 */
const unjudgedCount = computed(() => quizSet.value?.stats.unjudged ?? 0)

/** 正在判的题数（Q5c）：界面说「N 题判卷中」，与上面那条分开说 */
const judgingCount = computed(() => quizSet.value?.stats.judging ?? 0)

/**
 * 知识点按章节分组（§5：只列章节 + 短语，**不显示页码**）。
 *
 * 顺序就是后端给的顺序，前端不排序：这份清单是出题时的覆盖顺序，
 * 重排一遍会让「先讲哪一章」看起来像前端决定的。
 *
 * 每条带整份 item（不只是短语）：S5 起每条还要显示「以前考过的真题」，
 * 那几道题来自 `reference_questions`，只留字符串就拿不到。
 */
const knowledgePointGroups = computed<
  { chapter: string; points: QuizSetKnowledgePoint[] }[]
>(() => {
  const groups: { chapter: string; points: QuizSetKnowledgePoint[] }[] = []
  for (const item of quizSet.value?.knowledge_points ?? []) {
    let group = groups.find((entry) => entry.chapter === item.chapter)
    if (!group) {
      group = { chapter: item.chapter, points: [] }
      groups.push(group)
    }
    group.points.push(item)
  }
  return groups
})

/** 知识点 id → 短语：题目上只显示短语，不回显 id */
const knowledgePointText = computed(() => {
  const map = new Map<string, string>()
  for (const item of quizSet.value?.knowledge_points ?? []) {
    map.set(item.id, item.point)
  }
  return map
})

/**
 * 某题的知识点短语。挂不上（老数据、知识点被删）就是 null，题目照旧渲染——
 * 这只是额外提示，不该挡住做题。
 */
function knowledgePointOf(id: string | null): string | null {
  return id ? (knowledgePointText.value.get(id) ?? null) : null
}

const metaText = computed(() => {
  const set = quizSet.value
  if (!set) {
    return ''
  }
  const when = formatSetTime(set.completed_at ?? set.created_at)
  const parts = [`${set.generated_count} 题`]
  // 新卡没有难度（§5.4）：只在有值时拼，否则就是「5 题」而不是「5 题 · 未标注」
  if (set.difficulty) {
    parts.push(difficultyLabel(set.difficulty))
  }
  if (when) {
    parts.push(when)
  }
  return parts.join(' · ')
})

/** 状态不是 completed/partial 时页面显示套卡状态，而不是题目列表 */
const statusText = computed(() => {
  const set = quizSet.value
  if (!set) {
    return ''
  }
  if (set.status === 'pending' || set.status === 'running') {
    return `正在生成… ${progressTextOf(set)}`
  }
  return set.status === 'interrupted'
    ? failureTextOf(set)
    : `生成失败：${failureTextOf(set)}`
})

function messageOf(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback
}

/**
 * 判卷轮询器（Q5c §4.3）：提交立刻返回 pending，结论要等后台判完，所以这一页必须
 * 自己把详情拉回来，否则题目面板永远停在「正在判卷…」。
 *
 * 停止条件只写一处，就是 `hasLiveJudging()`：
 * **还有「未滞留的 pending」才轮询**。只看「不是全部 done」是不够的——被 kill 的行
 * 会永久停在 pending，那样前端每 2 秒打一次接口直到用户关页面。滞留（`stale`，
 * 后端算的）就是「这一轮已经死了」，轮询对它没有意义，留给用户点「重判」。
 */
let pollTimer: ReturnType<typeof setInterval> | null = null
/** 上一轮还没回来就不发下一轮，慢后端下避免请求叠加 */
let pollInFlight = false

function hasLiveJudging(): boolean {
  const quizzes = quizSet.value?.quizzes ?? []
  return quizzes.some(
    (quiz) => quiz.latest_attempt?.judge_status === 'pending' && !quiz.latest_attempt.stale,
  )
}

function stopPolling(): void {
  if (pollTimer !== null) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

/** 起停都走这里：间隔复用 `QUIZ_SET_POLL_INTERVAL_MS`，不另写一个数 */
function syncPolling(): void {
  if (!hasLiveJudging()) {
    stopPolling()
    return
  }
  if (pollTimer !== null) {
    return
  }
  pollTimer = setInterval(() => {
    void poll()
  }, QUIZ_SET_POLL_INTERVAL_MS)
}

/** 轮询一轮：静默刷新（不翻 isLoading，题目不闪），拉完再判一次要不要停 */
async function poll(): Promise<void> {
  if (pollInFlight) {
    return
  }
  pollInFlight = true
  try {
    quizSet.value = await getQuizSet(props.id)
  } catch {
    // 一次拉失败就停：这是后台动作，不为它弹错误条（用户没点任何东西）。
    // 下一次「答完一题」或刷新页面会重新拉起轮询。
    stopPolling()
    return
  } finally {
    pollInFlight = false
  }
  syncPolling()
}

/**
 * 拉详情。`silent` 用于答完一题后刷新统计：
 * 不翻 isLoading，题目列表原地留着，用户不会看到整页骨架闪一下。
 */
async function load(options: { silent?: boolean } = {}): Promise<void> {
  if (!options.silent) {
    isLoading.value = true
    loadError.value = null
  }
  try {
    quizSet.value = await getQuizSet(props.id)
  } catch (error) {
    loadError.value = messageOf(error, '试题集加载失败')
  } finally {
    if (!options.silent) {
      isLoading.value = false
    }
  }
  // 首屏 / 答完一题之后都可能带着「判卷中」的题回来：按这一份数据决定起不起轮询
  syncPolling()
}

function onAnswered(): void {
  void load({ silent: true })
}

async function onRenameConfirm(title: string): Promise<void> {
  renameOpen.value = false
  actionError.value = null
  try {
    const updated = await renameQuizSet(props.id, title)
    if (quizSet.value) {
      quizSet.value = { ...quizSet.value, title: updated.title }
    }
  } catch (error) {
    actionError.value = messageOf(error, '改名失败，请重试')
  }
}

function backToWorkspace(): void {
  void router?.push('/')
}

onMounted(() => {
  void load()
})

// 卸载（含切到别的套卡）必须清定时器：留着它会在组件销毁后继续打接口
onUnmounted(() => {
  stopPolling()
})
</script>

<template>
  <div class="quiz-set-page">
    <header class="quiz-set-page__head">
      <button type="button" class="quiz-set-page__back" @click="backToWorkspace">
        返回工作台
      </button>
      <div class="quiz-set-page__title-row">
        <h2 class="quiz-set-page__title">{{ quizSet?.title || '试题集' }}</h2>
        <!-- 只有「重练」复制出来的套卡需要标一下：同一批题会有两份，用户要能看出哪份是复制品 -->
        <span v-if="quizSet?.origin === 'cloned'" class="quiz-set-page__state">重练</span>
        <button
          v-if="quizSet"
          type="button"
          class="quiz-set-page__rename"
          data-action="rename"
          @click="renameOpen = true"
        >
          改名
        </button>
      </div>
      <p v-if="quizSet" class="quiz-set-page__meta">{{ metaText }}</p>
    </header>

    <p v-if="actionError" class="quiz-set-page__error" role="alert">{{ actionError }}</p>

    <p v-if="isLoading" class="quiz-set-page__note">试题集加载中…</p>
    <p v-else-if="loadError" class="quiz-set-page__error" role="alert">
      {{ loadError }}
      <button type="button" class="quiz-set-page__link" @click="load()">重试</button>
    </p>

    <template v-else-if="quizSet">
      <!-- 统计：题数 / 已做 / 正确率，全部来自 GET /quiz-sets/{id} 的 stats -->
      <div class="quiz-set-page__stats">
        <div class="quiz-set-page__stat">
          <span class="quiz-set-page__stat-label">题数</span>
          <span class="quiz-set-page__stat-value" data-stat="total">
            {{ quizSet.stats.total }}
          </span>
        </div>
        <div class="quiz-set-page__stat">
          <span class="quiz-set-page__stat-label">已做</span>
          <span class="quiz-set-page__stat-value" data-stat="attempted">
            {{ quizSet.stats.attempted }}
          </span>
        </div>
        <div class="quiz-set-page__stat">
          <span class="quiz-set-page__stat-label">正确率</span>
          <span class="quiz-set-page__stat-value" data-stat="accuracy">{{ accuracyText }}</span>
        </div>
      </div>

      <!--
        判卷中：只有真有题在判才出现。它和下面那条「未判」是两件事（Q5c §1.4）——
        正在判是正常的，说成「未判」会让每次提交都闪一次警报。
      -->
      <p v-if="judgingCount > 0" class="quiz-set-page__judging" data-stat="judging">
        {{ judgingCount }} 题判卷中，判完会自动更新。
      </p>

      <!--
        未判的题：只有真存在未判题才出现。它紧贴统计行，因为它说的就是那行数字的口径——
        正确率只算已判出的题，剩下的题既不算对也不算错。
      -->
      <p v-if="unjudgedCount > 0" class="quiz-set-page__unjudged" data-stat="unjudged">
        {{ unjudgedCount }} 题未判（判卷失败或判卷卡住了），正确率只按已判出的题算，这几题没算进去。
      </p>

      <!-- 本套覆盖的知识点：没有就整块不渲染（老套卡没有这份数据，§6 明确不回填） -->
      <section
        v-if="knowledgePointGroups.length > 0"
        class="quiz-set-page__kps"
        data-block="knowledge-points"
      >
        <h3 class="quiz-set-page__kps-title">本套覆盖的知识点</h3>
        <div
          v-for="group in knowledgePointGroups"
          :key="group.chapter"
          class="quiz-set-page__kp-group"
          :data-chapter="group.chapter"
        >
          <span class="quiz-set-page__kp-chapter">{{ group.chapter }}</span>
          <ul class="quiz-set-page__kp-list">
            <li
              v-for="point in group.points"
              :key="point.id"
              class="quiz-set-page__kp-point"
            >
              <span class="quiz-set-page__kp-text">{{ point.point }}</span>
              <!-- 参考题（S5）：这个点以前考过的真题。只读，不参与出题 -->
              <span
                v-if="referenceQuestionsText(point.reference_questions)"
                class="quiz-set-page__kp-refs"
                data-block="reference-questions"
              >
                {{ referenceQuestionsText(point.reference_questions) }}
              </span>
            </li>
          </ul>
        </div>
      </section>

      <!-- 没生成完 / 失败：只报状态，不摆一个点不动的题目列表 -->
      <div v-if="!canAnswer" class="quiz-set-page__status" role="status">
        <p class="quiz-set-page__status-line">{{ statusText }}</p>
        <p v-if="quizSet.status === 'partial'" class="quiz-set-page__note">
          已生成的题可以照常做，失败的题回产物区点「补全」。
        </p>
      </div>

      <div v-else class="quiz-set-page__questions">
        <QuizSetQuestion
          v-for="(question, index) in quizSet.quizzes"
          :key="question.id"
          :question="question"
          :set-id="quizSet.id"
          :index="index + 1"
          :notebook-id="quizSet.notebook_id"
          :quiz-type="quizType"
          :knowledge-point="knowledgePointOf(question.knowledge_point_id)"
          @answered="onAnswered"
        />
        <p v-if="quizSet.quizzes.length === 0" class="quiz-set-page__note">
          这套还没有题目。
        </p>
      </div>
    </template>

    <TextInputDialog
      :open="renameOpen"
      title="改试题集标题"
      label="标题"
      :initial="quizSet?.title ?? ''"
      @confirm="onRenameConfirm"
      @cancel="renameOpen = false"
    />
  </div>
</template>

<style scoped>
/* 独立页（不在工作台三栏里）：居中一列，窄屏仍可读 */
.quiz-set-page {
  max-width: 860px;
  margin: 0 auto;
  padding: 20px 20px 40px;
  overflow: auto;
}

.quiz-set-page__head {
  margin-bottom: 16px;
}

.quiz-set-page__back {
  margin-bottom: 12px;
  padding: 4px 10px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.quiz-set-page__back:hover {
  border-color: var(--color-accent);
  color: var(--color-text);
}

.quiz-set-page__title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.quiz-set-page__title {
  margin: 0;
  font-size: 19px;
  font-weight: 600;
}

.quiz-set-page__state {
  padding: 0 6px;
  border: 1px solid var(--color-border);
  border-radius: 4px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  line-height: 1.6;
}

.quiz-set-page__rename {
  padding: 2px 9px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.quiz-set-page__rename:hover {
  border-color: var(--color-accent);
  color: var(--color-text);
}

.quiz-set-page__meta {
  margin: 6px 0 0;
  color: var(--color-text-faint);
  font-size: var(--font-size-aux);
}

.quiz-set-page__note {
  margin: 0;
  padding: 6px 0;
  color: var(--color-text-faint);
  font-size: var(--font-size-aux);
}

.quiz-set-page__error {
  margin: 0 0 12px;
  color: var(--color-danger);
  font-size: var(--font-size-ui);
}

.quiz-set-page__link {
  padding: 0;
  border: 0;
  background: none;
  color: var(--color-link);
  font-size: var(--font-size-ui);
  text-decoration: underline;
}

.quiz-set-page__stats {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 16px;
}

.quiz-set-page__stat {
  display: flex;
  flex: 1 1 140px;
  flex-direction: column;
  gap: 4px;
  padding: 12px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
}

.quiz-set-page__stat-label {
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.quiz-set-page__stat-value {
  font-size: 22px;
  font-weight: 600;
}

/* 判卷中提示：中性色。它是「马上就好」，不该用未判那条的橙色警报 */
.quiz-set-page__judging {
  margin: -6px 0 12px;
  padding: 8px 12px;
  border: 1px solid var(--color-border);
  border-left: 3px solid var(--color-accent);
  border-radius: var(--radius-sm);
  background-color: var(--color-surface-2);
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  line-height: 1.6;
}

/* 未判提示：紧挨统计行，橙色边框——它修正的是上面那行数字的口径，不能当脚注 */
.quiz-set-page__unjudged {
  margin: -6px 0 16px;
  padding: 8px 12px;
  border: 1px solid var(--color-border);
  border-left: 3px solid var(--color-warning);
  border-radius: var(--radius-sm);
  background-color: var(--color-warning-soft);
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  line-height: 1.6;
}

.quiz-set-page__status {
  padding: 14px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface-2);
}

/* 知识点清单：按章节一小组，短语一行一个（不显示页码角标） */
.quiz-set-page__kps {
  margin-bottom: 16px;
  padding: 12px 14px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
}

.quiz-set-page__kps-title {
  margin: 0 0 8px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
  font-weight: 600;
}

.quiz-set-page__kp-group {
  display: flex;
  align-items: baseline;
  gap: 10px;
  padding: 3px 0;
}

.quiz-set-page__kp-chapter {
  flex: 0 0 auto;
  color: var(--color-text);
  font-size: var(--font-size-ui);
  font-weight: 600;
}

.quiz-set-page__kp-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 12px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.quiz-set-page__kp-point {
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

/* 参考题：跟在短语后面，弱一档——它是「以前考过」，不是这条知识点本身 */
.quiz-set-page__kp-refs {
  margin-left: 6px;
  color: var(--color-text-faint);
  font-size: 11px;
}

.quiz-set-page__status-line {
  margin: 0;
  color: var(--color-text);
  font-size: var(--font-size-ui);
}

.quiz-set-page__questions {
  display: flex;
  flex-direction: column;
  gap: 12px;
}
</style>