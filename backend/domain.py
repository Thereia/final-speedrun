"""领域状态词表：消息终态与运行终态。

这些词同时出现在三处——存储层（列值）、执行器（写运行记录）、接口层（返回给
前端）——所以放在一个不属于任何一层的模块里，谁都可以依赖它，谁都不能改它的
语义。放进 storage 会让执行器为了一个字符串去依赖数据库适配层，方向就反了。
"""

MESSAGE_STATUS_OK = "ok"
MESSAGE_STATUS_FAILED = "failed"
MESSAGE_STATUS_INTERRUPTED = "interrupted"


def uuid_text(value):
    """把各种来源的 id 规范成带横线的字符串。

    PostgreSQL 的 uuid 列回来是 ``uuid.UUID``；SQLite 的 ``CHAR(32)`` 回来是
    32 位十六进制文本。对外只给一种形状，比较和返回前端才不会一边命中一边不命中。
    ``None`` 原样透传。放这里而不是 storage：service 也要用，而 service 不许依赖
    存储适配层。
    """
    import uuid as _uuid

    if value is None:
        return None
    return str(_uuid.UUID(str(value)))


# 文件用途：课件走向量检索；试卷/作业只存原文，由 read_document 工具读取
FILE_CATEGORY_MATERIAL = "material"
FILE_CATEGORY_EXAM = "exam"

RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_INTERRUPTED = "interrupted"

# ----- 试题集状态机（docs/quiz-set-design.md §3） --------------------------
#
# 词表与「允许的迁移」放在这里，和接口、worker 共用一份：迁移表写在服务里的话，
# 判定与写库就会分成两处，改一处忘一处就是旧 quiz_generation_job 的老毛病。
QUIZ_SET_PENDING = "pending"
QUIZ_SET_RUNNING = "running"
QUIZ_SET_COMPLETED = "completed"
QUIZ_SET_PARTIAL = "partial"
QUIZ_SET_FAILED = "failed"
QUIZ_SET_INTERRUPTED = "interrupted"

QUIZ_SET_STATUSES = (
    QUIZ_SET_PENDING,
    QUIZ_SET_RUNNING,
    QUIZ_SET_COMPLETED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_FAILED,
    QUIZ_SET_INTERRUPTED,
)

# 规格 §3 的迁移表，逐条照抄。表外的组合一律拒绝（transition 返回 False）。
#
# (running, pending) 是 R2 新加的一条边：它只由收敛循环的「回收」使用
# （`quiz_set_service.reclaim_expired()`，租约过期但题没出够 → 放回待处理，
# 带退避）。别的路径不要拿它当「重试」用，用户重试走的是
# (partial/failed/interrupted, running)。
#
# 改这张表之前先读一眼：`quiz_sets.status` 只有同一个模块里的四条写入 SQL 能改，
# 每条都带自己的守卫判据，都不接受无条件的 `WHERE id = :id`：
#
# | 写入 SQL | 守卫 |
# |---|---|
# | `transition()`（业务与接口路径，含 finish / _fail_quietly） | status = ANY(前态) + 租约令牌 + 租约未过期（未传令牌时才不加令牌条件） |
# | `claim()` / `claim_next()`（认领） | status = ANY(可认领) + 可见时间已到 + 自动重试额度未满 |
# | `reclaim_expired()`（回收） | status='running' + 租约已过期（不带 owner、不带令牌） |
# | `finish_satisfied()`（收尾） | status='running' + 租约已过期 + 产物已够数 |
#
# 令牌与过期时间的分工是故意的：令牌守卫「持有者自己的写」，过期时间守卫
# 「收敛对没人续租的行动手」。收敛不知道令牌，要带就得先 SELECT 再写（先查后改）。
#
# 计数是缓存，判据用 `COUNT(quizzes)`：`quiz_set_terminal_status` 的入参是产物行数，
# 不是 `generated_count` 列（那个列在题落库之后才写，崩溃窗口里是陈旧的）。
# `failed_count` 不参与任何判定——它只数「这一次跑失败了几道」。
QUIZ_SET_TRANSITIONS = frozenset(
    {
        (QUIZ_SET_PENDING, QUIZ_SET_RUNNING),
        (QUIZ_SET_RUNNING, QUIZ_SET_COMPLETED),
        (QUIZ_SET_RUNNING, QUIZ_SET_PARTIAL),
        (QUIZ_SET_RUNNING, QUIZ_SET_FAILED),
        (QUIZ_SET_RUNNING, QUIZ_SET_INTERRUPTED),
        (QUIZ_SET_RUNNING, QUIZ_SET_PENDING),
        (QUIZ_SET_FAILED, QUIZ_SET_RUNNING),
        (QUIZ_SET_PARTIAL, QUIZ_SET_RUNNING),
        (QUIZ_SET_INTERRUPTED, QUIZ_SET_RUNNING),
    }
)

# worker 接手时可以起的全部前态：接口/自动重试只负责排期，真正把状态推成 running
# 的永远是认领那一次条件 UPDATE，重复排期就自然变成空操作。
#
# 注意它**不等于**「收敛循环自动派发的范围」：自动派发只挑 pending 与「自动重试
# 额度还没用完的 failed」（见下面的 QUIZ_SET_DISPATCHABLE）。partial 与
# interrupted 只有用户点了「补全」才会被认领——它们重跑要用户掏额度。
QUIZ_SET_CLAIMABLE = (
    QUIZ_SET_PENDING,
    QUIZ_SET_FAILED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_INTERRUPTED,
)

# 收敛循环自己派发的范围，比 QUIZ_SET_CLAIMABLE 窄。
#
# 为什么不能直接把 QUIZ_SET_CLAIMABLE 交给派发：`interrupted` 是「回收次数到顶」
# 的判死态，它的出路是用户手动补全（补全会把 lease_reclaims 归零）。若派发也认
# 它，回收把卡判死后的下一轮就会立刻把它抢回来重跑，`lease_reclaims` 只增不减、
# 进程被反复带走——上限 3 变成「每 30 秒烧一次额度」。`partial` 同理：按设计它等
# 用户决定要不要补，自动重跑是没人要的额度。
QUIZ_SET_DISPATCHABLE = (QUIZ_SET_PENDING, QUIZ_SET_FAILED)


def quiz_set_terminal_status(generated_count: int, requested_count: int) -> str:
    """按生成数判定收尾三态（规格 §3 写死的口径）。

    - generated == requested → completed
    - 0 < generated < requested → partial
    - generated == 0 → failed

    写成 >= 而不是 ==：requested_count 恒 >= 1，两者在正常数据上等价，而万一日后
    出现超额计数，落在 completed 比落进一个表里没有的第四态可控。
    """
    if generated_count >= requested_count:
        return QUIZ_SET_COMPLETED
    if generated_count > 0:
        return QUIZ_SET_PARTIAL
    return QUIZ_SET_FAILED
