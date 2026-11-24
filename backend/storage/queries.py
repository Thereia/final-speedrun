"""跨模块共享的 SQL 片段（唯一出处）。"""


def chunk_count_sql(file_ref: str, *, alias: str = "chunk_count") -> str:
    """单个文件的切片数（chunks 按 file_id 归属，与笔记本无关）。

    file_ref 由调用方给（``f.id`` / ``nf.file_id``），只接受代码内常量；
    alias 只用于沿用旧字段名（试卷名单历史上叫 segment_count）。
    """
    return f"(SELECT COUNT(*) FROM chunks c WHERE c.file_id = {file_ref}) AS {alias}"
