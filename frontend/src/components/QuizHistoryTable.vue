<template>
  <div class="quiz-history-table">
    <div v-if="loading" class="loading-state">
      <div class="spinner"></div>
      <span>加载中...</span>
    </div>

    <div v-else-if="records.length === 0" class="empty-state">
      <div class="empty-icon">📝</div>
      <p>还没有做题记录</p>
    </div>

    <div v-else class="table-wrapper">
      <table class="history-table">
        <thead>
          <tr>
            <th>题目</th>
            <th>难度</th>
            <th>对错</th>
            <th>用时</th>
            <th>时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="record in groupedRecords"
            :key="`${record.quiz_id}-${record.maxAttempt}`"
            class="record-row"
          >
            <td class="question-cell">
              <div class="question-text">
                {{ truncateText(record.question, 50) }}
              </div>
              <div class="attempts-hint" v-if="record.allAttempts.length > 1">
                查看全部尝试（{{ record.allAttempts.length }} 次）
              </div>
            </td>
            <td class="difficulty-cell">
              <span :class="`difficulty-badge difficulty-${record.difficulty}`">
                {{ difficultyLabel(record.difficulty) }}
              </span>
            </td>
            <td class="result-cell">
              <span
                :class="{
                  correct: record.is_correct,
                  partial: !record.is_correct && record.judge_verdict === 'partial',
                  incorrect: !record.is_correct && record.judge_verdict !== 'partial',
                }"
              >
                {{ record.is_correct ? '✓ 对' : record.judge_verdict === 'partial' ? '◐ 小错' : '✗ 错' }}
              </span>
            </td>
            <td class="time-cell">
              {{ formatTime(record.time_spent_seconds) }}
            </td>
            <td class="created-at-cell">
              {{ formatDate(record.created_at) }}
            </td>
            <td class="action-cell">
              <button
                v-if="record.allAttempts.length > 1"
                @click="toggleExpand(record.quiz_id)"
                class="btn-expand"
              >
                {{ expandedQuizzes.has(record.quiz_id) ? '收起' : '展开' }}
              </button>
              <button @click="retryQuiz(record.quiz_id)" class="btn-retry">
                再做一次
              </button>
            </td>
          </tr>

          <!-- 展开行：所有尝试 -->
          <template v-for="record in groupedRecords" :key="`${record.quiz_id}-expanded`">
            <tr
              v-if="expandedQuizzes.has(record.quiz_id)"
              class="expanded-row"
            >
              <td colspan="6" class="expanded-content">
                <div class="attempts-list">
                  <div
                    v-for="(attempt, idx) in record.allAttempts"
                    :key="idx"
                    :class="`attempt-item ${idx === 0 ? 'latest' : ''}`"
                  >
                    <div class="attempt-header">
                      <span class="attempt-number">第 {{ attempt.attempt_number }} 次尝试</span>
                      <span class="attempt-time">{{ formatDate(attempt.created_at) }}</span>
                      <!-- `allAttempts` 是**新→旧**排序（上面按 attempt_number 降序），
                           所以"最后一次尝试"是 idx 0，不是 idx length-1。
                           原来写反了，徽标一直挂在最早一次上。 -->
                      <span v-if="idx === 0" class="latest-badge">
                        最后一次（用于统计）
                      </span>
                    </div>

                    <div class="attempt-body">
                      <div class="attempt-result">
                        <span
                          :class="{
                            correct: attempt.is_correct,
                            partial: !attempt.is_correct && attempt.judge_verdict === 'partial',
                            incorrect: !attempt.is_correct && attempt.judge_verdict !== 'partial',
                          }"
                        >
                          {{ attempt.is_correct ? '✓ 正确' : attempt.judge_verdict === 'partial' ? '◐ 部分正确' : '✗ 错误' }}
                        </span>
                        <span class="attempt-time-spent">用时：{{ formatTime(attempt.time_spent_seconds) }}</span>
                      </div>

                      <div class="attempt-answer">
                        <div class="answer-section">
                          <label>我的答案：</label>
                          <div class="answer-text">{{ attempt.user_answer }}</div>
                        </div>

                        <!-- 参考答案只在后端给了才渲染（Q5b）：判对的填空 / 简答
                             是 null，这一块整块不出现，不摆一个空的标准答案 -->
                        <div v-if="attempt.correct_answer" class="answer-section">
                          <label>标准答案：</label>
                          <div class="answer-text correct-answer">
                            {{ attempt.correct_answer }}
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, withDefaults } from 'vue'

interface QuizRecord {
  quiz_id: string
  type: string
  question: string
  difficulty: string | null
  is_correct: boolean
  /**
   * 判卷三档（Q5b）。`partial` 要显示成「小错」——它落 `is_correct = false`，
   * 画成「错」会把「答了一半」和「全错」说成同一件事。缺字段按两档处理。
   */
  judge_verdict?: 'correct' | 'partial' | 'incorrect' | null
  user_answer: string
  /**
   * 参考答案：判对的填空 / 简答是 `null`（后端摘掉了），这一块整块不渲染。
   */
  correct_answer: string | null
  time_spent_seconds: number
  attempt_number: number
  created_at: string | null
  notebook_id: string
}

interface GroupedRecord {
  quiz_id: string
  question: string
  difficulty: string | null
  type: string
  is_correct: boolean
  judge_verdict: 'correct' | 'partial' | 'incorrect' | null
  time_spent_seconds: number
  created_at: string | null
  maxAttempt: number
  allAttempts: QuizRecord[]
}

interface Props {
  records: QuizRecord[]
  loading?: boolean
}

interface Emits {
  (e: 'refresh'): void
}

defineEmits<Emits>()

const props = withDefaults(defineProps<Props>(), {
  loading: false,
})

const expandedQuizzes = ref(new Set<string>())

const groupedRecords = computed(() => {
  const groups = new Map<string, QuizRecord[]>()

  // 按 quiz_id 分组
  for (const record of props.records) {
    if (!groups.has(record.quiz_id)) {
      groups.set(record.quiz_id, [])
    }
    groups.get(record.quiz_id)!.push(record)
  }

  // 对每组排序，取最后一条作为主显示
  const result: GroupedRecord[] = []
  for (const [quiz_id, attempts] of groups.entries()) {
    // 按 attempt_number 降序排序
    const sorted = attempts.sort((a, b) => b.attempt_number - a.attempt_number)
    const latest = sorted[0]

    result.push({
      quiz_id,
      question: latest.question,
      difficulty: latest.difficulty,
      type: latest.type,
      is_correct: latest.is_correct,
      judge_verdict: latest.judge_verdict ?? null,
      time_spent_seconds: latest.time_spent_seconds,
      created_at: latest.created_at,
      maxAttempt: latest.attempt_number,
      allAttempts: sorted, // 所有尝试，按新旧排序
    })
  }

  return result
})

function difficultyLabel(level: string | null): string {
  const labels: { [key: string]: string } = {
    easy: '简单',
    medium: '中等',
    hard: '困难',
  }
  return level ? labels[level] || level : '未标注'
}

function formatTime(seconds: number): string {
  if (seconds < 60) {
    return `${seconds}s`
  }
  const minutes = Math.floor(seconds / 60)
  const secs = seconds % 60
  return `${minutes}m ${secs}s`
}

function formatDate(dateStr: string | null): string {
  if (!dateStr) {
    return '-'
  }
  const date = new Date(dateStr)
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  const hours = String(date.getHours()).padStart(2, '0')
  const minutes = String(date.getMinutes()).padStart(2, '0')
  return `${month}-${day} ${hours}:${minutes}`
}

function truncateText(text: string, maxLen: number): string {
  return text.length > maxLen ? text.slice(0, maxLen) + '...' : text
}

function toggleExpand(quizId: string): void {
  if (expandedQuizzes.value.has(quizId)) {
    expandedQuizzes.value.delete(quizId)
  } else {
    expandedQuizzes.value.add(quizId)
  }
}

function retryQuiz(quizId: string): void {
  // TODO: 导航到答题页面，传入 quiz_id
  console.log('Retry quiz:', quizId)
}
</script>

<style scoped lang="less">
.quiz-history-table {
  width: 100%;

  .loading-state {
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 12px;
    padding: 40px;
    color: #999;

    .spinner {
      width: 20px;
      height: 20px;
      border: 2px solid #f3f3f3;
      border-top: 2px solid #667eea;
      border-radius: 50%;
      animation: spin 1s linear infinite;
    }

    @keyframes spin {
      0% {
        transform: rotate(0deg);
      }
      100% {
        transform: rotate(360deg);
      }
    }
  }

  .empty-state {
    text-align: center;
    padding: 60px 20px;
    color: #999;

    .empty-icon {
      font-size: 48px;
      margin-bottom: 12px;
    }

    p {
      font-size: 16px;
    }
  }

  .table-wrapper {
    overflow-x: auto;
  }

  .history-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 14px;

    thead {
      background: #f5f5f5;

      th {
        padding: 12px;
        text-align: left;
        font-weight: 600;
        color: #333;
        border-bottom: 2px solid #ddd;
      }
    }

    tbody {
      .record-row {
        border-bottom: 1px solid #eee;
        transition: background-color 0.2s;

        &:hover {
          background: #fafafa;
        }

        td {
          padding: 12px;
          vertical-align: middle;
        }
      }

      .question-cell {
        max-width: 300px;

        .question-text {
          color: #333;
          line-height: 1.4;
        }

        .attempts-hint {
          font-size: 12px;
          color: #667eea;
          margin-top: 4px;
          cursor: pointer;
        }
      }

      .difficulty-cell {
        .difficulty-badge {
          display: inline-block;
          padding: 4px 8px;
          border-radius: 4px;
          font-size: 12px;
          font-weight: 500;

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

      .result-cell {
        font-weight: 600;

        .correct {
          color: #2e7d32;
        }

        /* 部分正确（Q5b）：黄色「小错」——它不是「答错了」 */
        .partial {
          color: #9a6b1f;
        }

        .incorrect {
          color: #c62828;
        }
      }

      .time-cell,
      .created-at-cell {
        color: #666;
        font-size: 13px;
      }

      .action-cell {
        display: flex;
        gap: 8px;

        .btn-expand,
        .btn-retry {
          padding: 6px 12px;
          border: 1px solid #ddd;
          background: white;
          border-radius: 4px;
          cursor: pointer;
          font-size: 12px;
          transition: all 0.2s;

          &:hover {
            border-color: #667eea;
            color: #667eea;
          }
        }
      }
    }

    .expanded-row {
      .expanded-content {
        padding: 0;
        background: #f9f9f9;
      }

      .attempts-list {
        padding: 16px;

        .attempt-item {
          background: white;
          border: 1px solid #eee;
          border-radius: 6px;
          padding: 12px;
          margin-bottom: 12px;

          &.latest {
            border-left: 3px solid #667eea;
            background: #f8f9ff;
          }

          .attempt-header {
            display: flex;
            align-items: center;
            gap: 12px;
            margin-bottom: 8px;
            font-size: 13px;

            .attempt-number {
              font-weight: 600;
              color: #333;
            }

            .attempt-time {
              color: #999;
            }

            .latest-badge {
              background: #667eea;
              color: white;
              padding: 2px 6px;
              border-radius: 3px;
              font-size: 11px;
              font-weight: 500;
            }
          }

          .attempt-body {
            margin-top: 8px;

            .attempt-result {
              display: flex;
              gap: 12px;
              margin-bottom: 8px;
              font-size: 13px;

              .correct {
                color: #2e7d32;
                font-weight: 600;
              }

              /* 部分正确（Q5b）：与列表里的「小错」同一个颜色 */
              .partial {
                color: #9a6b1f;
                font-weight: 600;
              }

              .incorrect {
                color: #c62828;
                font-weight: 600;
              }

              .attempt-time-spent {
                color: #999;
              }
            }

            .attempt-answer {
              margin-top: 12px;

              .answer-section {
                margin-bottom: 8px;

                label {
                  display: block;
                  font-size: 12px;
                  font-weight: 600;
                  color: #666;
                  margin-bottom: 4px;
                }

                .answer-text {
                  background: #f5f5f5;
                  padding: 8px;
                  border-radius: 4px;
                  font-size: 13px;
                  color: #333;
                  line-height: 1.4;
                  word-break: break-word;

                  &.correct-answer {
                    background: #e8f5e9;
                    color: #2e7d32;
                  }
                }
              }
            }
          }
        }
      }
    }
  }
}
</style>
