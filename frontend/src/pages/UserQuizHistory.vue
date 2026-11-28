<template>
  <div class="user-quiz-history">
    <div class="page-head">
      <h2>我的做题</h2>
      <button type="button" class="btn-back" @click="backToWorkspace">返回工作台</button>
    </div>

    <!-- 统计卡片 -->
    <div class="stats-cards">
      <div class="stat-card">
        <div class="stat-label">总共做了</div>
        <div class="stat-value">{{ stats.unique_quizzes }}</div>
        <div class="stat-unit">道题（{{ stats.total_attempts }} 条记录）</div>
      </div>
      
      <div class="stat-card">
        <div class="stat-label">答对</div>
        <div class="stat-value">{{ stats.total_correct }}</div>
        <div class="stat-unit">条（基于最后一次尝试）</div>
      </div>
      
      <div class="stat-card">
        <div class="stat-label">总体正确率</div>
        <div class="stat-value">{{ (stats.overall_accuracy * 100).toFixed(1) }}%</div>
        <div class="stat-unit">{{ stats.total_attempts }} 条记录</div>
        <!--
          未判的题没进正确率的分子分母（Q4 §5）：不说出来，「100%」就会被读成「全对」，
          而实际可能是「答了 5 题，3 题判卷失败」。
        -->
        <div v-if="unjudgedQuizzes > 0" class="stat-unjudged" data-stat="unjudged">
          {{ unjudgedQuizzes }} 题未判（未计入正确率）
        </div>
      </div>
    </div>

    <!-- 按难度分类 -->
    <div class="difficulty-breakdown">
      <h3>按难度分类（基于最后一次尝试）</h3>
      <div class="difficulty-cards">
        <div
          v-for="(diff, level) in stats.by_difficulty"
          :key="level"
          class="difficulty-card"
        >
          <div class="difficulty-level">{{ difficultyLabel(String(level)) }}</div>
          <div class="difficulty-stats">
            <span>{{ diff.unique_quizzes }} 道题</span>
            <span>{{ diff.correct }}/{{ diff.total_attempts }} 对</span>
            <span class="accuracy">{{ (diff.accuracy * 100).toFixed(0) }}%</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 筛选器 -->
    <div class="filters">
      <div class="filter-group">
        <label>难度</label>
        <select v-model="filters.difficulty">
          <option value="">全部</option>
          <option value="easy">简单</option>
          <option value="medium">中等</option>
          <option value="hard">困难</option>
        </select>
      </div>

      <div class="filter-group">
        <label>笔记本</label>
        <select v-model="filters.notebook_id">
          <option value="">全部</option>
          <option v-for="nb in notebooks" :key="nb.notebook_id" :value="nb.notebook_id">
            {{ nb.title }}
          </option>
        </select>
      </div>

      <button @click="resetFilters" class="btn-reset">重置</button>
    </div>

    <!-- 做题历史表 -->
    <div class="history-section">
      <h3>做题历史</h3>
      <QuizHistoryTable
        :records="historyRecords"
        :loading="loading"
        @refresh="loadHistory"
      />
    </div>

    <!-- 分页 -->
    <div class="pagination" v-if="pagination.total > 0">
      <button
        :disabled="pagination.offset === 0"
        @click="previousPage"
        class="btn-nav"
      >
        上一页
      </button>
      <span class="page-info">
        第 {{ currentPage }} 页，共 {{ totalPages }} 页
      </span>
      <button
        :disabled="pagination.offset + pagination.limit >= pagination.total"
        @click="nextPage"
        class="btn-nav"
      >
        下一页
      </button>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted } from 'vue'
import { useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { useNotebooksStore } from '../stores/notebooks'
import QuizHistoryTable from '../components/QuizHistoryTable.vue'

const auth = useAuthStore()
const notebooks_store = useNotebooksStore()
const router = useRouter()

/** 做题历史是全局页，回工作台只有这一个出口（浏览器后退也行，但页面上要有按钮） */
function backToWorkspace(): void {
  void router?.push('/')
}

interface Stats {
  total_attempts: number
  unique_quizzes: number
  total_correct: number
  overall_accuracy: number
  /**
   * 最新一次作答还没判出结论的题数（Q4）。老后端没有这一项：缺了按 0 处理，
   * 也就是不显示那一行提示，而不是编一个数字出来。
   */
  unjudged_quizzes?: number
  by_difficulty: {
    [key: string]: {
      total_attempts: number
      unique_quizzes: number
      correct: number
      accuracy: number
    }
  }
}

interface HistoryRecord {
  quiz_id: string
  type: string
  question: string
  difficulty: string | null
  is_correct: boolean
  /** 判卷三档（Q5b）：`partial` 在表里显示成「小错」，不是「错」 */
  judge_verdict?: 'correct' | 'partial' | 'incorrect' | null
  user_answer: string
  /**
   * 参考答案（Q5b）：后端按 verdict 分叉，判对的填空 / 简答是 `null`。
   * 类型必须是 `string | null`，兜成空串会渲染出一行空白的标准答案。
   */
  correct_answer: string | null
  time_spent_seconds: number
  attempt_number: number
  created_at: string | null
  notebook_id: string
}

interface Pagination {
  total: number
  limit: number
  offset: number
}

const stats = ref<Stats>({
  total_attempts: 0,
  unique_quizzes: 0,
  total_correct: 0,
  overall_accuracy: 0,
  by_difficulty: {},
})

const historyRecords = ref<HistoryRecord[]>([])
const loading = ref(false)
const pagination = ref<Pagination>({ total: 0, limit: 20, offset: 0 })

const filters = ref({
  difficulty: '',
  notebook_id: '',
})

const notebooks = computed(() => notebooks_store.notebooks)

const currentPage = computed(() => Math.floor(pagination.value.offset / pagination.value.limit) + 1)
const totalPages = computed(() => Math.ceil(pagination.value.total / pagination.value.limit))

/**
 * 未判的题数（Q4 §5）：正确率只算已判出的题，缺字段/脏数据都当 0（不显示提示）。
 */
const unjudgedQuizzes = computed(() => {
  const value = Number(stats.value.unjudged_quizzes)
  return Number.isFinite(value) && value > 0 ? Math.round(value) : 0
})

function difficultyLabel(level: string): string {
  const labels: { [key: string]: string } = {
    easy: '简单',
    medium: '中等',
    hard: '困难',
    // 新题没有难度，后端按 `difficulty or "unknown"` 兜底成 unknown：不翻译就会把
    // 英文 "unknown" 直接摆到界面上（这个函数的兜底是原样返回）
    unknown: '未标注',
  }
  return labels[level] || level
}

async function loadHistory(): Promise<void> {
  loading.value = true
  try {
    const params = new URLSearchParams({
      limit: String(pagination.value.limit),
      offset: String(pagination.value.offset),
    })

    if (filters.value.difficulty) {
      params.append('difficulty', filters.value.difficulty)
    }
    if (filters.value.notebook_id) {
      params.append('notebook_id', filters.value.notebook_id)
    }

    const response = await fetch(`/api/user/quiz-history?${params}`, {
      headers: {
        Authorization: `Bearer ${auth.accessToken}`,
      },
    })

    if (!response.ok) {
      throw new Error(`Failed to load history: ${response.statusText}`)
    }

    const data = await response.json()
    stats.value = data.summary
    historyRecords.value = data.history
    pagination.value = data.pagination
  } catch (error) {
    console.error('Failed to load quiz history:', error)
  } finally {
    loading.value = false
  }
}

function resetFilters(): void {
  filters.value.difficulty = ''
  filters.value.notebook_id = ''
  pagination.value.offset = 0
  loadHistory()
}

function previousPage(): void {
  if (pagination.value.offset > 0) {
    pagination.value.offset -= pagination.value.limit
    loadHistory()
  }
}

function nextPage(): void {
  if (pagination.value.offset + pagination.value.limit < pagination.value.total) {
    pagination.value.offset += pagination.value.limit
    loadHistory()
  }
}

onMounted(async () => {
  await loadHistory()
})
</script>

<style scoped lang="less">
.user-quiz-history {
  padding: 20px;
  max-width: 1200px;
  margin: 0 auto;
}

.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 20px;

  h2 {
    margin: 0;
    font-size: 20px;
  }
}

.btn-back {
  padding: 6px 14px;
  border: 1px solid currentColor;
  border-radius: 6px;
  background: transparent;
  color: inherit;
  cursor: pointer;
}

.stats-cards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
  gap: 20px;
  margin-bottom: 30px;

  .stat-card {
    background: linear-gradient(135deg, #667eea 0%, #764ba2 100%);
    color: white;
    padding: 20px;
    border-radius: 8px;
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.1);

    .stat-label {
      font-size: 14px;
      opacity: 0.9;
      margin-bottom: 8px;
    }

    .stat-value {
      font-size: 32px;
      font-weight: bold;
      margin-bottom: 4px;
    }

    .stat-unit {
      font-size: 12px;
      opacity: 0.8;
    }

    /* 未判提示：卡片是渐变紫底，用一个压暗的小块和上面那个大数字区分开 */
    .stat-unjudged {
      display: inline-block;
      margin-top: 10px;
      padding: 2px 8px;
      border-radius: 4px;
      background: rgba(0, 0, 0, 0.18);
      font-size: 12px;
      font-weight: 600;
    }
  }
}

.difficulty-breakdown {
  margin-bottom: 30px;

  h3 {
    margin-bottom: 12px;
    font-size: 16px;
  }

  .difficulty-cards {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
    gap: 12px;

    .difficulty-card {
      background: #f5f5f5;
      padding: 12px;
      border-radius: 6px;
      border-left: 4px solid #667eea;

      .difficulty-level {
        font-weight: bold;
        margin-bottom: 8px;
        font-size: 14px;
      }

      .difficulty-stats {
        font-size: 12px;
        display: flex;
        flex-direction: column;
        gap: 4px;
        color: #666;

        .accuracy {
          font-weight: bold;
          color: #667eea;
        }
      }
    }
  }
}

.filters {
  display: flex;
  gap: 12px;
  margin-bottom: 20px;
  align-items: flex-end;

  .filter-group {
    display: flex;
    flex-direction: column;
    gap: 4px;

    label {
      font-size: 12px;
      font-weight: 500;
      color: #666;
    }

    select {
      padding: 8px 12px;
      border: 1px solid #ddd;
      border-radius: 4px;
      font-size: 14px;
      cursor: pointer;

      &:hover {
        border-color: #667eea;
      }

      &:focus {
        outline: none;
        border-color: #667eea;
        box-shadow: 0 0 0 2px rgba(102, 126, 234, 0.1);
      }
    }
  }

  .btn-reset {
    padding: 8px 16px;
    background: #f0f0f0;
    border: 1px solid #ddd;
    border-radius: 4px;
    cursor: pointer;
    font-size: 14px;
    transition: all 0.2s;

    &:hover {
      background: #e0e0e0;
    }
  }
}

.history-section {
  margin-bottom: 20px;

  h3 {
    margin-bottom: 12px;
    font-size: 16px;
  }
}

.pagination {
  display: flex;
  justify-content: center;
  align-items: center;
  gap: 12px;
  margin-top: 20px;

  .btn-nav {
    padding: 8px 16px;
    background: #667eea;
    color: white;
    border: none;
    border-radius: 4px;
    cursor: pointer;
    font-size: 14px;
    transition: all 0.2s;

    &:hover:not(:disabled) {
      background: #5568d3;
    }

    &:disabled {
      opacity: 0.5;
      cursor: not-allowed;
    }
  }

  .page-info {
    font-size: 14px;
    color: #666;
  }
}
</style>
