import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

/**
 * 试题集接口的形状测试。
 *
 * 后端在另一个分支并行实现，这个文件把「前端读什么、发什么」钉住：
 * 路径、参数名、请求体字段、响应缺字段时的行为（枚举补安全值、统计直接报错），
 * 都在 docs/quiz-set-design.md §4 里。
 * 后端如果换了字段名，这里会先红。
 */
const http = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
  patch: vi.fn(),
  delete: vi.fn(),
}))

vi.mock('../api/index', () => ({ default: http }))

import {
  createQuizSet,
  deleteQuizSet,
  duplicateQuizSet,
  fillQuizSetFailures,
  getQuizSet,
  listQuizSets,
  quizTypeOf,
  renameQuizSet,
} from '../api/quiz-sets'

/** 后端最完整的一条套卡（§2.1 全字段） */
const RAW_SET = {
  id: 'set-1',
  notebook_id: 'nb-1',
  title: '课件自测',
  source: 'past_exam',
  difficulty: 'hard',
  requested_count: 5,
  generated_count: 3,
  failed_count: 2,
  status: 'partial',
  origin: 'cloned',
  error_message: 'LLM 超时',
  auto_retries_used: 1,
  created_at: '2026-11-25T14:00:00Z',
  started_at: '2026-11-25T14:00:10Z',
  completed_at: '2026-11-25T14:03:00Z',
}

beforeEach(() => {
  vi.clearAllMocks()
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('GET /quiz-sets', () => {
  it('按 notebook_id 拉列表，并读 { quiz_sets: [] }', async () => {
    http.get.mockResolvedValue({ data: { quiz_sets: [RAW_SET] } })

    const list = await listQuizSets('nb-1')

    expect(http.get).toHaveBeenCalledWith('/quiz-sets', { params: { notebook_id: 'nb-1' } })
    expect(list).toHaveLength(1)
    expect(list[0]).toMatchObject({ id: 'set-1', status: 'partial', generated_count: 3 })
  })

  it('缺字段的套卡按安全值补齐（坏数据不该让整块产物区渲染不出来）', async () => {
    http.get.mockResolvedValue({ data: { quiz_sets: [{ id: 'set-2' }] } })

    const [set] = await listQuizSets('nb-1')

    expect(set).toEqual({
      id: 'set-2',
      notebook_id: '',
      title: '',
      source: 'material',
      // 难度缺失/未知一律收敛成 null：兜底成 'medium' 会让新卡显示假难度
      difficulty: null,
      requested_count: 0,
      generated_count: 0,
      failed_count: 0,
      status: 'failed',
      origin: 'generated',
      error_message: null,
      auto_retries_used: 0,
      created_at: '',
      started_at: null,
      completed_at: null,
      // Q2：缺字段时收敛成空数组（= 卡片不查知识点提炼进度），不是 undefined
      source_file_ids: [],
    })
  })

  it('裸数组也认，少一层包裹不至于整块空白', async () => {
    http.get.mockResolvedValue({ data: [RAW_SET] })
    expect(await listQuizSets('nb-1')).toHaveLength(1)
  })
})

describe('POST /quiz-sets', () => {
  it('请求体只有 notebook_id / requested_count（难度与来源都不在里面了）', async () => {
    http.post.mockResolvedValue({
      data: { ...RAW_SET, status: 'pending', generated_count: 0, completed_at: null },
    })

    const created = await createQuizSet('nb-1', { count: 4 })

    expect(http.post).toHaveBeenCalledWith('/quiz-sets', {
      notebook_id: 'nb-1',
      requested_count: 4,
    })
    // 建完就是 pending：前端立刻渲染灰卡，不等生成
    expect(created.status).toBe('pending')
  })

  it('选了资料与方向就带上 file_ids / topic', async () => {
    http.post.mockResolvedValue({ data: { ...RAW_SET } })

    await createQuizSet('nb-1', {
      count: 3,
      fileIds: ['f-lex', 'f-parse'],
      topic: '第 3 章 LR 分析',
    })

    expect(http.post).toHaveBeenCalledWith('/quiz-sets', {
      notebook_id: 'nb-1',
      requested_count: 3,
      file_ids: ['f-lex', 'f-parse'],
      topic: '第 3 章 LR 分析',
    })
  })

  it('约定：省略 file_ids 与空数组同义（= 全部可用资料），所以空数组一律不发', async () => {
    http.post.mockResolvedValue({ data: { ...RAW_SET } })

    await createQuizSet('nb-1', {
      count: 2,
      fileIds: [],
      // 空串也不该出现：留空就是「按整份资料覆盖」
      topic: '   ',
    })

    const body = http.post.mock.calls[0]?.[1] as Record<string, unknown>
    // S5：出题只有课件一条路，请求体里绝不该再出现 source
    expect('source' in body).toBe(false)
    expect('file_ids' in body).toBe(false)
    expect('topic' in body).toBe(false)
  })
})

describe('GET /quiz-sets/{id}', () => {
  it('读题目列表，stats 原样透传（正确率不自己重算）', async () => {
    http.get.mockResolvedValue({
      data: {
        ...RAW_SET,
        quizzes: [
          { id: 'q-1', question: '题干一', difficulty: 'hard', options: ['a', 'b'] },
          // options 是空数组的脏数据要收敛成 null（填空题）
          { id: 'q-2', question: '题干二', difficulty: null, options: [] },
        ],
        // accuracy 与 correct / attempted 故意对不上：后端说 0.4 就是 0.4，
        // 前端要是自己算一遍就会变成 0.5，两边口径又分叉
        stats: { total: 2, attempted: 2, correct: 1, accuracy: 0.4 },
      },
    })

    const detail = await getQuizSet('set-1')

    expect(http.get).toHaveBeenCalledWith('/quiz-sets/set-1')
    expect(detail.quizzes).toHaveLength(2)
    expect(detail.quizzes[0]?.options).toEqual(['a', 'b'])
    expect(detail.quizzes[1]?.options).toBeNull()
    // unjudged / judging（Q4 / Q5c）都在「缺字段按 0」这条规则里：
    // 老后端照样能打开这套卡
    expect(detail.stats).toEqual({
      total: 2,
      attempted: 2,
      correct: 1,
      accuracy: 0.4,
      judging: 0,
      unjudged: 0,
    })
  })

  it('stats.judging 读得出来，且与 unjudged 各算一格', async () => {
    http.get.mockResolvedValueOnce({
      data: {
        ...RAW_SET,
        quizzes: [],
        // 两个都在判、一个已经判不出来：正判完之前界面既要说「2 题判卷中」
        // 也要说「1 题未判」，两个数各自独立
        stats: { total: 5, attempted: 2, correct: 1, accuracy: 1, judging: 2, unjudged: 1 },
      },
    })
    const detail = await getQuizSet('set-1')
    expect(detail.stats.judging).toBe(2)
    expect(detail.stats.unjudged).toBe(1)

    // 脏数据（负数 / 字符串 / 缺失）：按 0，不是 NaN
    for (const judging of [-1, 'oops', null, undefined]) {
      http.get.mockResolvedValueOnce({
        data: {
          ...RAW_SET,
          quizzes: [],
          stats: { total: 1, attempted: 0, correct: 0, accuracy: 0, judging },
        },
      })
      expect((await getQuizSet('set-1')).stats.judging).toBe(0)
    }
  })

  it('stats.unjudged 读得出来；脏数据一律按 0，不让一行提示把整页打红', async () => {
    http.get.mockResolvedValueOnce({
      data: {
        ...RAW_SET,
        quizzes: [],
        stats: { total: 5, attempted: 5, correct: 2, accuracy: 1, unjudged: 3 },
      },
    })
    expect((await getQuizSet('set-1')).stats.unjudged).toBe(3)

    // 负数 / 字符串 / 完全缺失：都是 0（「没有未判的题」），不是 NaN
    for (const unjudged of [-2, 'oops', null, undefined]) {
      http.get.mockResolvedValueOnce({
        data: {
          ...RAW_SET,
          quizzes: [],
          stats: { total: 1, attempted: 0, correct: 0, accuracy: 0, unjudged },
        },
      })
      expect((await getQuizSet('set-1')).stats.unjudged).toBe(0)
    }
  })

  it('每题的 quiz_type 原样透传，认不出的值收敛成 null（不抛错）', async () => {
    http.get.mockResolvedValue({
      data: {
        ...RAW_SET,
        quizzes: [
          { id: 'q-1', question: '题干一', quiz_type: 'single_choice', options: ['a', 'b'] },
          { id: 'q-2', question: '题干二', quiz_type: 'fill_blank', options: null },
          { id: 'q-3', question: '题干三', quiz_type: 'short_answer', options: null },
          // 后端没给 / 给了没见过的值：收敛成 null，界面退回旧推断
          { id: 'q-4', question: '题干四', options: ['a', 'b'] },
          { id: 'q-5', question: '题干五', quiz_type: 'essay', options: null },
        ],
        stats: { total: 5, attempted: 0, correct: 0, accuracy: 0, unjudged: 0 },
      },
    })

    const detail = await getQuizSet('set-1')

    expect(detail.quizzes.map((quiz) => quiz.quiz_type)).toEqual([
      'single_choice',
      'fill_blank',
      'short_answer',
      null,
      null,
    ])
  })

  it('每题带 latest_attempt：答过的读出来，没答过/脏数据都是 null', async () => {
    http.get.mockResolvedValue({
      data: {
        ...RAW_SET,
        quizzes: [
          {
            id: 'q-1',
            question: '题干一',
            options: ['a', 'b'],
            latest_attempt: {
              user_answer: 'a',
              correct_answer: 'a',
              is_correct: true,
              attempt_number: 2,
              created_at: '2026-11-25T14:05:00Z',
            },
          },
          { id: 'q-2', question: '题干二', options: null, latest_attempt: null },
          // 形状不对的记录不能算「答过」：否则页面会渲染出一个空的结果面板
          { id: 'q-3', question: '题干三', options: null, latest_attempt: 'oops' },
        ],
        // stats 是必须字段（缺了就抛错，见下一个用例），这里只是把它凑齐
        stats: { total: 3, attempted: 1, correct: 1, accuracy: 1 },
      },
    })

    const detail = await getQuizSet('set-1')

    expect(detail.quizzes[0]?.latest_attempt).toEqual({
      user_answer: 'a',
      correct_answer: 'a',
      is_correct: true,
      // Q4 的判卷字段：详情接口未必带它们，缺了就是 null（界面按 is_correct 推）
      judge_status: null,
      judge_reason: null,
      // Q5b 的三档：缺了同样是 null（老后端只认两档）
      judge_verdict: null,
      // Q5c：滞留是后端算的，老后端没有这一项就按 false（=「还在判」），不猜 true
      stale: false,
      attempt_number: 2,
      created_at: '2026-11-25T14:05:00Z',
    })
    expect(detail.quizzes[1]?.latest_attempt).toBeNull()
    expect(detail.quizzes[2]?.latest_attempt).toBeNull()
  })

  it('latest_attempt 的参考答案保留 null 与三档（Q5b：判对不给答案）', async () => {
    http.get.mockResolvedValue({
      data: {
        ...RAW_SET,
        quizzes: [
          {
            id: 'q-1',
            question: '题干一',
            options: null,
            latest_attempt: {
              user_answer: '短作业优先',
              // 判对的填空：后端摘掉了参考答案
              correct_answer: null,
              is_correct: true,
              judge_status: 'done',
              judge_verdict: 'correct',
              judge_reason: '答到了',
              attempt_number: 1,
              created_at: '2026-11-28T10:05:00Z',
            },
          },
          {
            id: 'q-2',
            question: '题干二',
            options: null,
            latest_attempt: {
              user_answer: '只答了结论',
              correct_answer: null,
              is_correct: false,
              judge_status: 'done',
              judge_verdict: 'partial',
              judge_reason: '部分正确：命中 1/3 条要点',
              attempt_number: 1,
              created_at: '2026-11-28T10:06:00Z',
            },
          },
        ],
        stats: { total: 2, attempted: 2, correct: 1, accuracy: 0.5 },
      },
    })

    const detail = await getQuizSet('set-1')

    // null 必须活着：兜成空串会在界面上渲染出一行空白的「标准答案」
    expect(detail.quizzes[0]?.latest_attempt?.correct_answer).toBeNull()
    expect(detail.quizzes[0]?.latest_attempt?.judge_verdict).toBe('correct')
    expect(detail.quizzes[1]?.latest_attempt?.judge_verdict).toBe('partial')
    expect(detail.quizzes[1]?.latest_attempt?.judge_reason).toContain('部分正确')
  })

  it('stats 缺字段或整个缺失 → 抛错（后端契约破了，不自己补算假数字）', async () => {
    // 少了 accuracy：以前会拿 correct / attempted 现算一个，把后端口径复制了一份
    http.get.mockResolvedValueOnce({
      data: {
        ...RAW_SET,
        quizzes: [{ id: 'q-1', question: '题干', options: null }],
        stats: { total: 1, attempted: 1, correct: 1 },
      },
    })
    await expect(getQuizSet('set-1')).rejects.toThrow('stats')

    // 整个 stats 都没有：题数也不许拿题目列表长度顶
    http.get.mockResolvedValueOnce({
      data: { ...RAW_SET, quizzes: [{ id: 'q-1', question: '题干', options: null }] },
    })
    await expect(getQuizSet('set-1')).rejects.toThrow('stats')
  })

  it('知识点与每题的 knowledge_point_id 读得出来', async () => {
    http.get.mockResolvedValue({
      data: {
        ...RAW_SET,
        quizzes: [
          { id: 'q-1', question: '题干一', options: null, knowledge_point_id: 'kp-1' },
          { id: 'q-2', question: '题干二', options: null },
        ],
        knowledge_points: [
          { id: 'kp-1', file_id: 'f-parse', page: 3, chapter: '语法分析', point: 'LL(1) 判定条件' },
          // 页码可能没有（DOCX）：null 就是 null，不编一个 0
          { id: 'kp-2', file_id: 'f-lex', page: null, chapter: '词法分析', point: '正规式到 NFA' },
        ],
        stats: { total: 2, attempted: 0, correct: 0, accuracy: 0 },
      },
    })

    const detail = await getQuizSet('set-1')

    expect(detail.knowledge_points).toHaveLength(2)
    expect(detail.knowledge_points[0]).toEqual({
      id: 'kp-1',
      file_id: 'f-parse',
      page: 3,
      chapter: '语法分析',
      point: 'LL(1) 判定条件',
      // S5：参考题按笔记本级那一行的 id 查；老知识点没有它（null）也没有参考题
      point_id: null,
      reference_questions: [],
    })
    expect(detail.knowledge_points[1]?.page).toBeNull()
    expect(detail.quizzes[0]?.knowledge_point_id).toBe('kp-1')
    // 没挂知识点的题：null，不是 undefined（模板里少一层判断）
    expect(detail.quizzes[1]?.knowledge_point_id).toBeNull()
  })

  it('每题的 slot 读得出来；缺字段按 null，不编成 0', async () => {
    http.get.mockResolvedValueOnce({
      data: {
        ...RAW_SET,
        quizzes: [
          { id: 'q-1', question: '题干一', options: ['A', 'B'], slot: 0 },
          { id: 'q-2', question: '题干二', options: null, slot: 3 },
          // 回滚到 R2 之后插入的老行没有位置
          { id: 'q-3', question: '题干三', options: null },
        ],
        stats: { total: 3, attempted: 0, correct: 0, accuracy: 0 },
      },
    })

    const detail = await getQuizSet('set-1')

    expect(detail.quizzes.map((quiz) => quiz.slot)).toEqual([0, 3, null])
  })

  it('知识点是增强字段：缺失 / 脏数据只降级，不抛错（与 stats 的处理相反）', async () => {
    http.get.mockResolvedValue({
      data: {
        ...RAW_SET,
        quizzes: [{ id: 'q-1', question: '题干', options: null }],
        // 老套卡根本没有这个字段
        stats: { total: 1, attempted: 0, correct: 0, accuracy: 0 },
      },
    })
    expect((await getQuizSet('set-1')).knowledge_points).toEqual([])

    http.get.mockResolvedValueOnce({
      data: {
        ...RAW_SET,
        quizzes: [{ id: 'q-1', question: '题干', options: null }],
        knowledge_points: [
          // 没有短语 / 不是对象 / 整条不是数组：都跳过，不让一块坏数据白屏
          { id: 'kp-1', chapter: '语法分析' },
          'oops',
          null,
        ],
        stats: { total: 1, attempted: 0, correct: 0, accuracy: 0 },
      },
    })
    expect((await getQuizSet('set-1')).knowledge_points).toEqual([])

    http.get.mockResolvedValueOnce({
      data: {
        ...RAW_SET,
        quizzes: [{ id: 'q-1', question: '题干', options: null }],
        knowledge_points: { id: 'kp-1' },
        stats: { total: 1, attempted: 0, correct: 0, accuracy: 0 },
      },
    })
    expect((await getQuizSet('set-1')).knowledge_points).toEqual([])
  })
})

describe('套卡的动作端点', () => {
  it('改名走 PATCH /quiz-sets/{id}，只带 title', async () => {
    http.patch.mockResolvedValue({ data: { ...RAW_SET, title: '新标题' } })

    const updated = await renameQuizSet('set-1', '新标题')

    expect(http.patch).toHaveBeenCalledWith('/quiz-sets/set-1', { title: '新标题' })
    expect(updated.title).toBe('新标题')
  })

  it('补全 / 重试都走 fill-failures，重练走 duplicate，删除走 DELETE', async () => {
    http.post.mockResolvedValue({ data: { ...RAW_SET, status: 'running' } })
    http.delete.mockResolvedValue({ data: null })

    await fillQuizSetFailures('set-1')
    await duplicateQuizSet('set-1')
    await deleteQuizSet('set-1')

    expect(http.post).toHaveBeenNthCalledWith(1, '/quiz-sets/set-1/fill-failures')
    expect(http.post).toHaveBeenNthCalledWith(2, '/quiz-sets/set-1/duplicate')
    expect(http.delete).toHaveBeenCalledWith('/quiz-sets/set-1')
  })

  it('id 做 URL 编码，不把特殊字符拼进路径', async () => {
    http.post.mockResolvedValue({ data: RAW_SET })

    await duplicateQuizSet('a/b c')

    expect(http.post).toHaveBeenCalledWith('/quiz-sets/a%2Fb%20c/duplicate')
  })
})

describe('来源 → submit 的 quiz_type', () => {
  it('课件 / 试卷分别映射成 material_quiz / past_exam_quiz', () => {
    expect(quizTypeOf('material')).toBe('material_quiz')
    expect(quizTypeOf('past_exam')).toBe('past_exam_quiz')
  })
})
