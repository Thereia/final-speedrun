"""领域状态词表：消息终态与运行终态。

这些词同时出现在三处——存储层（列值）、执行器（写运行记录）、接口层（返回给
前端）——所以放在一个不属于任何一层的模块里，谁都可以依赖它，谁都不能改它的
语义。放进 storage 会让执行器为了一个字符串去依赖数据库适配层，方向就反了。
"""

MESSAGE_STATUS_OK = "ok"
MESSAGE_STATUS_FAILED = "failed"
MESSAGE_STATUS_INTERRUPTED = "interrupted"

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
QUIZ_SET_TRANSITIONS = frozenset(
    {
        (QUIZ_SET_PENDING, QUIZ_SET_RUNNING),
        (QUIZ_SET_RUNNING, QUIZ_SET_COMPLETED),
        (QUIZ_SET_RUNNING, QUIZ_SET_PARTIAL),
        (QUIZ_SET_RUNNING, QUIZ_SET_FAILED),
        (QUIZ_SET_RUNNING, QUIZ_SET_INTERRUPTED),
        (QUIZ_SET_FAILED, QUIZ_SET_RUNNING),
        (QUIZ_SET_PARTIAL, QUIZ_SET_RUNNING),
        (QUIZ_SET_INTERRUPTED, QUIZ_SET_RUNNING),
    }
)

# worker 接手时可以起的全部前态：接口/自动重试只负责排期，真正把状态推成 running
# 的永远是 worker 那一次条件 UPDATE，重复排期就自然变成空操作。
QUIZ_SET_CLAIMABLE = (
    QUIZ_SET_PENDING,
    QUIZ_SET_FAILED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_INTERRUPTED,
)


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
