
from storage import dialect

STALE_SECONDS_PARAM = "judge_stale_seconds"


def stale_before_sql() -> str:
    return dialect.sql_now_minus_interval(f":{STALE_SECONDS_PARAM}")


def stale_params(seconds: int) -> dict:
    return {STALE_SECONDS_PARAM: seconds}


def chunk_count_sql(file_ref: str, *, alias: str = "chunk_count") -> str:
    return f"(SELECT COUNT(*) FROM chunks c WHERE c.file_id = {file_ref}) AS {alias}"


ADVISORY_LOCK_SQL = dialect.advisory_xact_lock()
