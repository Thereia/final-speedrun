"""跨模块共享的 SQL 片段（唯一出处）。"""

from storage import dialect

# 判卷滞留判据的参数名与表达式：详情 / 重判准入 / claim CAS 三处共用一份。
# 表达式住在这里而不是 ``services/judge_scheduler.py``：它是 SQL，仓库层要用，
# 而 ``storage`` 不许反向 import ``services``（见结构用例的 import 方向断言）。
STALE_SECONDS_PARAM = "judge_stale_seconds"


def stale_before_sql() -> str:
    """「早于这一刻 = 滞留」的表达式；参数名见 ``STALE_SECONDS_PARAM``。"""
    return dialect.sql_now_minus_interval(f":{STALE_SECONDS_PARAM}")


def stale_params(seconds: int) -> dict:
    """与 ``stale_before_sql`` 配对的参数值。"""
    return {STALE_SECONDS_PARAM: seconds}


def chunk_count_sql(file_ref: str, *, alias: str = "chunk_count") -> str:
    """单个文件的切片数（chunks 按 file_id 归属，与笔记本无关）。

    file_ref 由调用方给（``f.id`` / ``nf.file_id``），只接受代码内常量；
    alias 只用于沿用旧字段名（试卷名单历史上叫 segment_count）。
    """
    return f"(SELECT COUNT(*) FROM chunks c WHERE c.file_id = {file_ref}) AS {alias}"


# 笔记本级咨询锁的表达式：知识点提炼与试卷分类都用它串行化同一本笔记本的写。
# 放在 storage 而不是某个模块的 repository：两个模块都要用，放在其中一边会让
# 另一边的仓库层反向依赖它（exam → files），模块边界就破了。
ADVISORY_LOCK_SQL = dialect.advisory_xact_lock()
