
MESSAGE_STATUS_OK = "ok"
MESSAGE_STATUS_FAILED = "failed"
MESSAGE_STATUS_INTERRUPTED = "interrupted"


def uuid_text(value):
    import uuid as _uuid

    if value is None:
        return None
    return str(_uuid.UUID(str(value)))


FILE_CATEGORY_MATERIAL = "material"
FILE_CATEGORY_EXAM = "exam"

RUN_STATUS_COMPLETED = "completed"
RUN_STATUS_FAILED = "failed"
RUN_STATUS_INTERRUPTED = "interrupted"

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

QUIZ_SET_CLAIMABLE = (
    QUIZ_SET_PENDING,
    QUIZ_SET_FAILED,
    QUIZ_SET_PARTIAL,
    QUIZ_SET_INTERRUPTED,
)

QUIZ_SET_DISPATCHABLE = (QUIZ_SET_PENDING, QUIZ_SET_FAILED)


def quiz_set_terminal_status(generated_count: int, requested_count: int) -> str:
    if generated_count >= requested_count:
        return QUIZ_SET_COMPLETED
    if generated_count > 0:
        return QUIZ_SET_PARTIAL
    return QUIZ_SET_FAILED
