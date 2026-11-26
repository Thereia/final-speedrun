<script lang="ts">
/** 同页面可能同时开多个弹层，用模块级递增 id 保证 aria 关联不串（同 TextInputDialog） */
let dialogIdSeed = 0
</script>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { NotebookFile } from '../../api/notebooks'
import type { CreateQuizSetOptions, QuizKind, QuizSetSource } from '../../api/quiz-sets'
import { QUIZ_SET_MAX_COUNT, QUIZ_SET_MIN_COUNT } from '../../stores/quizSets'

/**
 * 生成试题集表单：数量 / 来源 + 资料多选 + 可选方向。
 *
 * 难度下拉**删掉了**（§5）：档位由模型自己写、写完还能被另一个模型推翻，两个环节
 * 都被调研否掉；留一个下拉框，用户只会以为自己在控制什么。
 *
 * 用「来源」而不是「类型」：合表后题目不再分类，课件题 / 试卷题的区别落在套卡上；
 * 少了这一项就永远生成不出试卷题，那条路径等于死的。
 *
 * 「资料」这一项只管这一次出题用哪几份（§2.1）：它和右栏那份 `is_enabled`
 * （问答检索范围）是两套勾选，不能复用——为出题取消勾选不该连带改掉问答范围。
 */
const props = defineProps<{
  open: boolean
  submitting: boolean
  /** 当前笔记本的文件（未按来源过滤）：表单自己按「来源」筛出这次能选的那一批 */
  files?: NotebookFile[]
}>()
const emit = defineEmits<{ confirm: [options: CreateQuizSetOptions]; cancel: [] }>()

interface Option<T> {
  value: T
  label: string
}

const SOURCES: Option<QuizSetSource>[] = [
  { value: 'material', label: '课件' },
  { value: 'past_exam', label: '试卷' },
]

/**
 * 题型是「选择有什么」，不是「选择只要什么」（用户原话，§6）：勾了两种就应该两种
 * 都出现，后端按**绝对 slot** 轮转让它们交替。
 *
 * 简答置灰而不是不渲染：枚举里已经有这一项，用户看得到进度预期；Q1 不打开是因为
 * 判分链路还是文本全等（简答要模型判卷）。
 */
interface TypeOption {
  value: QuizKind
  label: string
  disabled?: boolean
  hint?: string
}

const QUIZ_TYPES: TypeOption[] = [
  { value: 'single_choice', label: '单选题' },
  { value: 'fill_blank', label: '填空题' },
  {
    value: 'short_answer',
    label: '简答题',
    disabled: true,
    hint: '简答题与 AI 判卷在 Q2',
  },
]

/** 勾选顺序不重要，提交前按后端那份固定顺序归一（轮转序列才可复现） */
const TYPE_ORDER: QuizKind[] = ['single_choice', 'fill_blank']

const DEFAULT_COUNT = 5

const uid = `quiz-generate-${++dialogIdSeed}`
const titleId = `${uid}-title`

const count = ref<number>(DEFAULT_COUNT)
const source = ref<QuizSetSource>('material')
/** 默认两种都要：与后端省略时的默认一致，所以省略也等价（这里显式带上更好读） */
const quizTypes = ref<QuizKind[]>(['single_choice', 'fill_blank'])
/** 可选方向：空串 = 按整份资料覆盖（提交时不带 topic） */
const topic = ref('')

/**
 * 勾选状态存**没勾的**那几个，而不是勾了的。
 *
 * 「默认全选」于是不需要初始化动作：一个空集合就是全选，晚到的文件也自动算上；
 * 只有用户主动取消才往里加一条。反过来存「已选」，打开时就要把当时的文件抄一遍，
 * 文件晚到或换来源时还得重抄，容易抄漏。
 */
const deselectedIds = ref<string[]>([])

/** 本次来源对应的文件：试卷只列 exam，课件列其余（与 FilePanel / 产物区同一口径） */
const candidates = computed<NotebookFile[]>(() => {
  const files = props.files ?? []
  return source.value === 'past_exam'
    ? files.filter((file) => file.category === 'exam')
    : files.filter((file) => file.category !== 'exam')
})

/**
 * 有切片才能出题。现有「笔记本详情」只给 `chunk_count`，看不到 embedding 是否回填，
 * 所以这里只能拦住「根本没有切片」这一种；向量缺失由后端 400 兜底（§2.2 规则 5）。
 *
 * 只对课件判定：试卷走「读卷 → 仿写」，本来就整份不切片
 * （库里试卷的 chunk_count 一直是 0），照抄这条会把整条试卷路径锁死。
 */
function isUsable(file: NotebookFile): boolean {
  if (source.value === 'past_exam') {
    return true
  }
  return Number(file.chunk_count) > 0
}

/** 这批里真正能出题的 id：提交只带它们，禁用项永远进不了 file_ids */
const usableIds = computed(() =>
  candidates.value.filter((file) => isUsable(file)).map((file) => file.file_id),
)

function isSelected(fileId: string): boolean {
  return !deselectedIds.value.includes(fileId)
}

/**
 * 勾选框显示状态 = 能出题 且 没被取消。
 * 不可用的文件必须显示成未勾：显示「勾上了但灰着」会让人以为它也算在这次范围里，
 * 而它其实进不了 file_ids。
 */
function checkedOf(file: NotebookFile): boolean {
  return isUsable(file) && isSelected(file.file_id)
}

function toggle(fileId: string, event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  const rest = deselectedIds.value.filter((id) => id !== fileId)
  deselectedIds.value = checked ? rest : [...rest, fileId]
}

/**
 * 输入框里可能是空串或超界值（用户正在打字），提交时再夹到区间，
 * 边打边纠正会让输入框自己跳数字。
 */
const normalizedCount = computed(() => {
  const value = Math.round(Number(count.value))
  if (!Number.isFinite(value)) {
    return DEFAULT_COUNT
  }
  return Math.min(QUIZ_SET_MAX_COUNT, Math.max(QUIZ_SET_MIN_COUNT, value))
})

function hasType(type: QuizKind): boolean {
  return quizTypes.value.includes(type)
}

/** 一种都不勾就没有题型可出：后端会 400，本地先拦住（按钮也置灰） */
const canSubmit = computed(() => quizTypes.value.length > 0)

function toggleType(type: QuizKind, event: Event): void {
  const checked = (event.target as HTMLInputElement).checked
  const rest = quizTypes.value.filter((item) => item !== type)
  quizTypes.value = TYPE_ORDER.filter((item) =>
    checked ? item === type || rest.includes(item) : rest.includes(item),
  )
}

function onConfirm(): void {
  if (props.submitting || !canSubmit.value) {
    return
  }
  const picked = usableIds.value.filter(isSelected)
  // 契约（§2.1）：`file_ids` 省略或空数组都等于「该来源下全部已启用课件」。
  // 既然同义就只留一种写法：全选不传（后端走默认路径），一份都不勾按契约也是
  // 「全部可用资料」，同样不传——绝不发一个会被读成「什么都没选」的空数组。
  const fileIds =
    picked.length === 0 || picked.length === usableIds.value.length ? undefined : picked
  // 按后端固定顺序归一：勾选顺序不该影响轮转序列
  const types = TYPE_ORDER.filter((type) => quizTypes.value.includes(type))
  emit('confirm', {
    count: normalizedCount.value,
    source: source.value,
    quizTypes: types,
    ...(fileIds ? { fileIds } : {}),
    ...(topic.value.trim() ? { topic: topic.value.trim() } : {}),
  })
}

// 换来源就是换一批文件：上一批的取消勾选不该跟过来（新一批默认全选）
watch(source, () => {
  deselectedIds.value = []
})

// 每次打开都回到默认值：上次关掉时的选择不该偷偷留着
watch(
  () => props.open,
  (open) => {
    if (!open) {
      return
    }
    count.value = DEFAULT_COUNT
    source.value = 'material'
    quizTypes.value = ['single_choice', 'fill_blank']
    topic.value = ''
    deselectedIds.value = []
    void nextTick(() => {
      const input = document.getElementById(`${uid}-count`)
      if (input instanceof HTMLInputElement) {
        input.focus()
        input.select()
      }
    })
  },
)
</script>

<template>
  <Teleport to="body">
    <div v-if="props.open" class="quiz-generate" @keydown.esc.stop.prevent="emit('cancel')">
      <div class="quiz-generate__panel" role="dialog" aria-modal="true" :aria-labelledby="titleId">
        <h2 :id="titleId" class="quiz-generate__title">生成试题集</h2>
        <p class="quiz-generate__hint">
          按当前笔记本的资料出一道套题，生成期间可以继续做别的事。
        </p>

        <label class="quiz-generate__label" :for="`${uid}-count`">
          数量（{{ QUIZ_SET_MIN_COUNT }}–{{ QUIZ_SET_MAX_COUNT }}）
        </label>
        <input
          :id="`${uid}-count`"
          v-model.number="count"
          class="quiz-generate__count"
          type="number"
          :min="QUIZ_SET_MIN_COUNT"
          :max="QUIZ_SET_MAX_COUNT"
          step="1"
        />

        <span class="quiz-generate__label">题型</span>
        <div class="quiz-generate__row" role="group" aria-label="题型">
          <label
            v-for="option in QUIZ_TYPES"
            :key="option.value"
            class="quiz-generate__type"
            :title="option.hint"
          >
            <input
              type="checkbox"
              class="quiz-generate__type-input"
              :data-type="option.value"
              :checked="hasType(option.value)"
              :disabled="option.disabled"
              @change="toggleType(option.value, $event)"
            />
            <span class="quiz-generate__type-label">{{ option.label }}</span>
          </label>
        </div>
        <p v-if="!canSubmit" class="quiz-generate__note">至少选一种题型。</p>

        <span class="quiz-generate__label">来源</span>
        <div class="quiz-generate__row" role="group" aria-label="来源">
          <button
            v-for="option in SOURCES"
            :key="option.value"
            type="button"
            class="quiz-generate__choice quiz-generate__source"
            :class="{ 'quiz-generate__choice--on': source === option.value }"
            :aria-pressed="source === option.value"
            @click="source = option.value"
          >
            {{ option.label }}
          </button>
        </div>

        <label class="quiz-generate__label" :for="`${uid}-topic`">方向（可选）</label>
        <input
          :id="`${uid}-topic`"
          v-model="topic"
          class="quiz-generate__topic"
          type="text"
          placeholder="第 3 章 LR 分析"
        />

        <span class="quiz-generate__label">资料</span>
        <ul v-if="candidates.length > 0" class="quiz-generate__files" role="group" aria-label="资料">
          <li v-for="file in candidates" :key="file.file_id" class="quiz-generate__file">
            <label class="quiz-generate__file-label">
              <input
                type="checkbox"
                class="quiz-generate__file-input"
                :data-file-id="file.file_id"
                :checked="checkedOf(file)"
                :disabled="!isUsable(file)"
                @change="toggle(file.file_id, $event)"
              />
              <span class="quiz-generate__file-title">{{ file.title }}</span>
            </label>
            <span v-if="!isUsable(file)" class="quiz-generate__file-reason">
              该文件没有切片，无法出题
            </span>
          </li>
        </ul>
        <p v-else class="quiz-generate__note">
          {{ source === 'past_exam' ? '这个笔记本还没有试卷资料' : '这个笔记本还没有课件资料' }}
        </p>
        <p v-if="candidates.length > 0" class="quiz-generate__note">
          默认全选；一份都不勾等于用全部可用资料出题。
        </p>

        <div class="quiz-generate__actions">
          <button type="button" class="quiz-generate__button" @click="emit('cancel')">
            取消
          </button>
          <button
            type="button"
            class="quiz-generate__button quiz-generate__button--confirm quiz-generate__confirm"
            :disabled="props.submitting || !canSubmit"
            @click="onConfirm"
          >
            {{ props.submitting ? '提交中…' : '开始生成' }}
          </button>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.quiz-generate {
  position: fixed;
  inset: 0;
  z-index: 100;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
  background-color: var(--color-overlay);
}

.quiz-generate__panel {
  width: min(360px, 100%);
  padding: 20px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-md);
  background-color: var(--color-surface);
  box-shadow: var(--shadow-overlay);
}

.quiz-generate__title {
  margin: 0 0 6px;
  font-size: var(--font-size-title);
  font-weight: 600;
}

.quiz-generate__hint {
  margin: 0 0 14px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.quiz-generate__label {
  display: block;
  margin: 12px 0 6px;
  color: var(--color-text-muted);
  font-size: var(--font-size-aux);
}

.quiz-generate__count {
  width: 88px;
  padding: 6px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
}

.quiz-generate__count:focus {
  border-color: var(--color-accent);
  outline: none;
}

.quiz-generate__topic {
  width: 100%;
  padding: 6px 8px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: var(--color-bg);
  color: var(--color-text);
  font-size: var(--font-size-ui);
}

.quiz-generate__topic:focus {
  border-color: var(--color-accent);
  outline: none;
}

/* 资料可能十几份：给个上限，弹层本身不要长到出屏（不做美化，只保证不挤爆） */
.quiz-generate__files {
  max-height: 148px;
  margin: 0;
  padding: 0;
  overflow: auto;
  list-style: none;
}

.quiz-generate__file {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  padding: 3px 0;
}

.quiz-generate__file-label {
  display: flex;
  align-items: baseline;
  gap: 6px;
  min-width: 0;
  font-size: var(--font-size-ui);
}

.quiz-generate__file-input {
  flex: none;
  margin: 0;
}

.quiz-generate__file-title {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 禁用项：连标题一起压暗，别让人以为是漏了勾 */
.quiz-generate__file-input:disabled + .quiz-generate__file-title {
  color: var(--color-text-faint);
}

.quiz-generate__file-reason {
  color: var(--color-text-faint);
  font-size: var(--font-size-aux);
}

.quiz-generate__note {
  margin: 6px 0 0;
  color: var(--color-text-faint);
  font-size: var(--font-size-aux);
  line-height: 1.6;
}

.quiz-generate__row {
  display: flex;
  gap: 8px;
}

/* 题型：勾选框 + 文案，简答那一项置灰（Q2 才做） */
.quiz-generate__type {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: var(--font-size-ui);
}

.quiz-generate__type-input {
  margin: 0;
}

.quiz-generate__type-input:disabled + .quiz-generate__type-label {
  color: var(--color-text-faint);
}

.quiz-generate__choice {
  padding: 6px 12px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.quiz-generate__choice:hover {
  border-color: var(--color-accent);
  color: var(--color-text);
}

.quiz-generate__choice--on {
  border-color: var(--color-accent);
  background-color: var(--color-accent-soft);
  color: var(--color-text);
  font-weight: 600;
}

.quiz-generate__actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 20px;
}

.quiz-generate__button {
  padding: 7px 16px;
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  background-color: transparent;
  color: var(--color-text-muted);
  font-size: var(--font-size-ui);
}

.quiz-generate__button:hover {
  color: var(--color-text);
}

.quiz-generate__button--confirm {
  border-color: transparent;
  background-color: var(--color-accent);
  color: var(--color-on-accent);
  font-weight: 600;
}

.quiz-generate__button--confirm:hover:not(:disabled) {
  background-color: var(--color-accent-hover);
}

.quiz-generate__button--confirm:disabled {
  cursor: not-allowed;
  opacity: 0.45;
}

@media (pointer: coarse) {
  .quiz-generate__button,
  .quiz-generate__choice {
    min-height: 44px;
  }
}
</style>
