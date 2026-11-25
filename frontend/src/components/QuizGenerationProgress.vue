<template>
  <div v-if="visible" class="progress-dialog-backdrop">
    <div class="progress-dialog">
      <div class="dialog-header">
        <h2>生成题目进度</h2>
        <button @click="close" class="btn-close">✕</button>
      </div>

      <div class="dialog-body">
        <div class="progress-info">
          <div class="progress-label">
            正在生成 <span class="highlight">{{ job.progress.total }}</span> 道题...
          </div>
          <div class="progress-bar-container">
            <div
              class="progress-bar"
              :style="{
                width: `${(job.progress.completed / job.progress.total) * 100}%`,
              }"
            />
          </div>
          <div class="progress-stats">
            <span class="stat">已完成：<strong>{{ job.progress.completed }}</strong></span>
            <span class="stat">失败：<strong class="failed">{{ job.progress.failed }}</strong></span>
            <span class="stat">剩余：<strong>{{ job.progress.total - job.progress.completed - job.progress.failed }}</strong></span>
          </div>
        </div>

        <div class="status-section">
          <div :class="`status-badge status-${job.status}`">
            {{ statusLabel(job.status) }}
          </div>
          <div v-if="job.status === 'completed'" class="success-message">
            ✓ 生成完成！{{ job.progress.completed }} 道题已添加到题库
          </div>
          <div v-else-if="job.status === 'failed'" class="error-message">
            ✗ 生成失败，请稍后重试
          </div>
        </div>

        <!-- 已生成的题目预览 -->
        <div v-if="job.quizzes.length > 0" class="quizzes-preview">
          <h3>已生成题目（{{ job.quizzes.length }}）</h3>
          <div class="quizzes-list">
            <div v-for="quiz in job.quizzes" :key="quiz.id" class="quiz-item">
              <div class="quiz-header">
                <span class="quiz-type" :class="`type-${quiz.quiz_type}`">
                  {{ quizTypeLabel(quiz.quiz_type) }}
                </span>
                <span class="difficulty-badge" :class="`difficulty-${quiz.difficulty}`">
                  {{ difficultyLabel(quiz.difficulty) }}
                </span>
              </div>
              <div class="quiz-question">{{ truncateText(quiz.question, 80) }}</div>
            </div>
          </div>
        </div>
      </div>

      <div class="dialog-footer">
        <button
          v-if="job.status !== 'in_progress'"
          @click="onActionClick"
          :class="`btn-action ${
            job.status === 'completed' ? 'btn-success' : 'btn-retry'
          }`"
        >
          {{ job.status === 'completed' ? '查看题目' : '重试生成' }}
        </button>
        <button @click="close" class="btn-cancel">{{ job.status === 'in_progress' ? '后台生成' : '关闭' }}</button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, watch, onMounted, onUnmounted } from 'vue'

interface JobProgress {
  total: number
  completed: number
  failed: number
}

interface Quiz {
  id: string
  question: string
  difficulty: string
  quiz_type: string
  options: string[] | null
}

interface GenerationJob {
  job_id: string
  status: 'pending' | 'in_progress' | 'completed' | 'failed'
  progress: JobProgress
  quizzes: Quiz[]
  created_at: string
  completed_at: string | null
}

interface Props {
  visible: boolean
  jobId?: string
}

interface Emits {
  (e: 'close'): void
  (e: 'action'): void
}

const props = defineProps<Props>()
const emit = defineEmits<Emits>()

const job = ref<GenerationJob>({
  job_id: '',
  status: 'pending',
  progress: { total: 0, completed: 0, failed: 0 },
  quizzes: [],
  created_at: new Date().toISOString(),
  completed_at: null,
})

let pollInterval: ReturnType<typeof setInterval> | null = null

function statusLabel(status: string): string {
  const labels: { [key: string]: string } = {
    pending: '等待中',
    in_progress: '生成中',
    completed: '已完成',
    failed: '失败',
  }
  return labels[status] || status
}

function difficultyLabel(level: string | null): string {
  const labels: { [key: string]: string } = {
    easy: '简单',
    medium: '中等',
    hard: '困难',
  }
  return level ? labels[level] || level : '未标注'
}

function quizTypeLabel(type: string): string {
  return type === 'material_quiz' ? '教材题' : '试卷题'
}

function truncateText(text: string, maxLen: number): string {
  return text.length > maxLen ? text.slice(0, maxLen) + '...' : text
}

function close(): void {
  emit('close')
  if (pollInterval) {
    clearInterval(pollInterval)
  }
}

function onActionClick(): void {
  if (job.value.status === 'completed') {
    close()
    emit('action')
  } else {
    // TODO: 重试生成
    console.log('Retry generation')
  }
}

async function pollJobStatus(): Promise<void> {
  if (!props.jobId) return

  try {
    // TODO: 获取实际的 notebook_id（通过路由参数或全局状态）
    const notebookId = 'placeholder-notebook-id'
    const response = await fetch(
      `/api/notebooks/${notebookId}/quizzes/generate-job/${props.jobId}`,
      {
        headers: {
          Authorization: `Bearer ${localStorage.getItem('token') || ''}`,
        },
      }
    )

    if (!response.ok) {
      throw new Error(`Failed to fetch job status: ${response.statusText}`)
    }

    const data = await response.json()
    job.value = data

    // 如果任务完成或失败，停止轮询
    if (job.value.status !== 'in_progress' && pollInterval) {
      clearInterval(pollInterval)
      pollInterval = null
    }
  } catch (error) {
    console.error('Failed to poll job status:', error)
  }
}

onMounted(() => {
  if (props.visible && props.jobId) {
    // 立即查询一次
    pollJobStatus()

    // 然后每 2 秒轮询一次
    pollInterval = setInterval(() => {
      pollJobStatus()
    }, 2000)
  }
})

onUnmounted(() => {
  if (pollInterval) {
    clearInterval(pollInterval)
  }
})

watch(
  () => props.jobId,
  (newJobId) => {
    if (newJobId && props.visible) {
      // 重新开始轮询
      if (pollInterval) {
        clearInterval(pollInterval)
      }
      pollJobStatus()
      pollInterval = setInterval(() => {
        pollJobStatus()
      }, 2000)
    }
  }
)
</script>

<style scoped lang="less">
.progress-dialog-backdrop {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;

  .progress-dialog {
    background: white;
    border-radius: 8px;
    box-shadow: 0 10px 40px rgba(0, 0, 0, 0.2);
    width: 90%;
    max-width: 600px;
    max-height: 80vh;
    overflow-y: auto;
    display: flex;
    flex-direction: column;

    .dialog-header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      padding: 20px;
      border-bottom: 1px solid #eee;

      h2 {
        margin: 0;
        font-size: 18px;
        color: #333;
      }

      .btn-close {
        background: none;
        border: none;
        font-size: 24px;
        cursor: pointer;
        color: #999;
        padding: 0;
        width: 30px;
        height: 30px;
        display: flex;
        align-items: center;
        justify-content: center;

        &:hover {
          color: #333;
        }
      }
    }

    .dialog-body {
      padding: 20px;
      flex: 1;

      .progress-info {
        margin-bottom: 24px;

        .progress-label {
          font-size: 14px;
          color: #666;
          margin-bottom: 12px;

          .highlight {
            color: #667eea;
            font-weight: 600;
          }
        }

        .progress-bar-container {
          height: 8px;
          background: #f0f0f0;
          border-radius: 4px;
          overflow: hidden;
          margin-bottom: 12px;

          .progress-bar {
            height: 100%;
            background: linear-gradient(90deg, #667eea 0%, #764ba2 100%);
            transition: width 0.3s ease;
          }
        }

        .progress-stats {
          display: grid;
          grid-template-columns: repeat(3, 1fr);
          gap: 12px;
          font-size: 13px;

          .stat {
            background: #f5f5f5;
            padding: 8px;
            border-radius: 4px;
            color: #666;

            strong {
              color: #333;
              font-weight: 600;

              &.failed {
                color: #c62828;
              }
            }
          }
        }
      }

      .status-section {
        margin-bottom: 20px;

        .status-badge {
          display: inline-block;
          padding: 6px 12px;
          border-radius: 4px;
          font-size: 12px;
          font-weight: 600;
          margin-bottom: 12px;

          &.status-pending,
          &.status-in_progress {
            background: #e3f2fd;
            color: #1976d2;
          }

          &.status-completed {
            background: #e8f5e9;
            color: #2e7d32;
          }

          &.status-failed {
            background: #ffebee;
            color: #c62828;
          }
        }

        .success-message,
        .error-message {
          font-size: 14px;
          padding: 8px 0;
        }

        .success-message {
          color: #2e7d32;
        }

        .error-message {
          color: #c62828;
        }
      }

      .quizzes-preview {
        margin-top: 20px;
        border-top: 1px solid #eee;
        padding-top: 20px;

        h3 {
          font-size: 14px;
          margin-bottom: 12px;
          color: #333;
        }

        .quizzes-list {
          max-height: 300px;
          overflow-y: auto;

          .quiz-item {
            background: #f9f9f9;
            border: 1px solid #eee;
            border-radius: 4px;
            padding: 12px;
            margin-bottom: 8px;

            .quiz-header {
              display: flex;
              gap: 8px;
              margin-bottom: 6px;

              .quiz-type {
                font-size: 11px;
                font-weight: 600;
                padding: 2px 6px;
                border-radius: 3px;

                &.type-material_quiz {
                  background: #e3f2fd;
                  color: #1976d2;
                }

                &.type-past_exam_quiz {
                  background: #f3e5f5;
                  color: #7b1fa2;
                }
              }

              .difficulty-badge {
                font-size: 11px;
                font-weight: 600;
                padding: 2px 6px;
                border-radius: 3px;

                &.difficulty-easy {
                  background: #e8f5e9;
                  color: #2e7d32;
                }

                &.difficulty-medium {
                  background: #fff3e0;
                  color: #e65100;
                }

                &.difficulty-hard {
                  background: #ffebee;
                  color: #c62828;
                }
              }
            }

            .quiz-question {
              font-size: 13px;
              color: #333;
              line-height: 1.4;
            }
          }
        }
      }
    }

    .dialog-footer {
      display: flex;
      gap: 12px;
      justify-content: flex-end;
      padding: 16px 20px;
      border-top: 1px solid #eee;
      background: #f9f9f9;

      .btn-action,
      .btn-cancel {
        padding: 8px 16px;
        border: none;
        border-radius: 4px;
        font-size: 14px;
        cursor: pointer;
        transition: all 0.2s;

        &:hover {
          transform: translateY(-2px);
          box-shadow: 0 2px 8px rgba(0, 0, 0, 0.1);
        }
      }

      .btn-success {
        background: #2e7d32;
        color: white;

        &:hover {
          background: #1b5e20;
        }
      }

      .btn-retry {
        background: #667eea;
        color: white;

        &:hover {
          background: #5568d3;
        }
      }

      .btn-cancel {
        background: #f0f0f0;
        color: #666;

        &:hover {
          background: #e0e0e0;
        }
      }
    }
  }
}
</style>
