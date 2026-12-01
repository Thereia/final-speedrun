"""SQL 方言片段：唯一知道 PostgreSQL 与 SQLite 写法差别的地方。

为什么有这个模块
----------------
仓库要支持两种启动形态（本地 SQLite / 线上 PostgreSQL），而两边的写法在
几处**必然不同**：当前时间、时间加减、数组参数、JSON 数组（判存在 / 追加）、
首尾空白、事务级 advisory lock、无穷小哨兵、行锁、类型强转。
把这些差别收在一个模块里，仓库层的每条 SQL 只写一遍，换方言时改这里，
不用回到 20 个文件里逐条找 ``now()``。

约定
----
1. 片段函数返回**一段 SQL 文本**，拼进 f-string；参数名带冒号（如 ``':lease_seconds'``）
   由调用方原样传进来，本模块不绑定参数值。
2. 参数值的方言差异（数组在 PG 是 list、在 SQLite 是 JSON 文本）走 ``any_param``，
   与 ``any_list`` 配对使用。
3. 业务代码不 import 本模块；只有 ``storage/`` 下的仓库可以。这条由
   ``tests/test_storage_sql_structure.py`` 守着。

SQLite 侧的取舍
---------------
- 时间列按 SQLAlchemy 的默认行为存 ISO 文本，比较按字典序，与 PG 的 timestamptz
  语义在「同一时钟、同一格式」下等价；``datetime()`` 会丢掉微秒，租约判据只需要
  秒级精度，这是有意的。
- 没有行锁，``for_update_skip_locked()`` 返回空串。SQLite 单写者，认领仍靠
  ``UPDATE ... WHERE ... RETURNING`` 的原子性，不靠行锁。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any, Sequence

POSTGRES = "postgresql"
SQLITE = "sqlite"

# kind -> (PostgreSQL 类型名, SQLite 类型名)
_CAST_TYPES = {
    "text": ("text", "TEXT"),
    "int": ("int", "INTEGER"),
    "uuid": ("uuid", "TEXT"),
    "bool": ("boolean", "INTEGER"),
    "json": ("jsonb", "TEXT"),
    "ts": ("timestamptz", "TEXT"),
    # ``numeric`` 只服务于「取整之前那一次除法」：PG 侧 ``::numeric`` 让整数相除不走
    # 整数除法（5/2 = 2.5 而不是 2），SQLite 侧只有 REAL 能表达同一件事——写成
    # ``NUMERIC`` 的话亲和性会把两个整数留在整数域，除法又变回截断，那是另一个结果。
    "numeric": ("numeric", "REAL"),
}


@lru_cache(maxsize=1)
def current_dialect() -> str:
    """当前进程连的是哪种库。只读一次配置，之后走缓存。

    延迟 import config：本模块会被仓库层在导入期引用，而单测里不该为了拿一个
    片段就去读 .env。
    """
    from config import get_settings

    url = get_settings().database_url
    return SQLITE if url.startswith("sqlite") else POSTGRES


def _resolve(dialect: str | None) -> str:
    return dialect or current_dialect()


def sql_now(dialect: str | None = None) -> str:
    """当前时间。"""
    if _resolve(dialect) == SQLITE:
        # 带毫秒，与 SQLAlchemy 写进去的 ISO 文本格式对齐
        return "strftime('%Y-%m-%d %H:%M:%f', 'now')"
    return "now()"


def interval_after(base: str, seconds_param: str, dialect: str | None = None) -> str:
    """``base`` 之后 ``seconds_param`` 秒。

    ``seconds_param`` 是 SQL 参数名（含冒号），如 ``':lease_seconds'``。
    """
    if _resolve(dialect) == SQLITE:
        return f"datetime({base}, '+' || {seconds_param} || ' seconds')"
    return f"{base} + make_interval(secs => {seconds_param})"


def sql_now_minus_interval(seconds_param: str, dialect: str | None = None) -> str:
    """``当前时间 - seconds_param 秒``，用于「早于这一刻 = 滞留」这类判据。"""
    if _resolve(dialect) == SQLITE:
        return f"datetime('now', '-' || {seconds_param} || ' seconds')"
    return f"now() - make_interval(secs => {seconds_param})"


def sql_now_minus(seconds: int, dialect: str | None = None) -> str:
    """``当前时间 - 固定秒数``（字面量，不是参数）。"""
    if _resolve(dialect) == SQLITE:
        return f"datetime('now', '-{int(seconds)} seconds')"
    return f"now() - interval '{int(seconds)} second'"


def never(dialect: str | None = None) -> str:
    """「比任何真实时间都早」的哨兵，用于 COALESCE 的可空时间列。"""
    if _resolve(dialect) == SQLITE:
        return "'0001-01-01 00:00:00'"
    return "'-infinity'::timestamptz"


def any_list(column: str, param: str, cast: str | None = None, dialect: str | None = None) -> str:
    """``column`` 命中参数里的任一值。与 ``any_param`` 配对使用。

    ``cast='uuid'`` 时 PG 侧显式转数组类型（asyncpg 推断不出来）。
    """
    if _resolve(dialect) == SQLITE:
        return f"{column} IN (SELECT value FROM json_each({param}))"
    if cast:
        return f"{column} = ANY(CAST({param} AS {cast}[]))"
    return f"{column} = ANY({param})"


def any_param(values: Sequence[Any], dialect: str | None = None) -> Any:
    """``any_list`` 的配套参数值：PG 要 list，SQLite 要 JSON 文本。

    SQLite 分支把 UUID 统一成 32 位十六进制：``Uuid`` 列在 SQLite 上落的就是
    ``CHAR(32)``。传进来的可能是 ``uuid.UUID``、带横线的字符串或已经不带横线的
    字符串（调用方来源不同），三种都要归一，否则会静默匹配 0 行。
    """
    if _resolve(dialect) == SQLITE:
        return json.dumps([_sqlite_scalar(v) for v in values])
    return list(values)


def _sqlite_scalar(value: Any) -> Any:
    """单个值的 SQLite 形态：UUID / 像 UUID 的字符串 → 32 位十六进制。"""
    if isinstance(value, uuid.UUID):
        return value.hex
    if isinstance(value, str):
        try:
            return uuid.UUID(value).hex
        except ValueError:
            return value
    return value


def uuid_param(value: uuid.UUID | str, dialect: str | None = None) -> Any:
    """单个 UUID 参数的规范化：SQLite 十六进制、PG uuid 对象。"""
    if isinstance(value, str):
        value = uuid.UUID(value)
    if _resolve(dialect) == SQLITE:
        return value.hex
    return value


def uuid_text(value: Any) -> Any:
    """把 RETURNING / 原始 SQL 读回来的 id 规范成带横线的字符串。

    两种方言给的类型不同：PG 的 uuid 列回来就是 ``uuid.UUID``，SQLite 的 ``CHAR(32)``
    回来是 32 位十六进制字符串。对外一个形状（带横线），比较和返回 API 才不会一边
    命中一边不命中。None 原样透传。
    """
    if value is None:
        return None
    return str(uuid.UUID(str(value)))


def dt_param(value: datetime, dialect: str | None = None) -> datetime:
    """时间参数的规范化：一律 UTC。

    SQLite 的比较是文本字典序，SQLAlchemy 的 DateTime 存的是 naive 字符串，
    所以 SQLite 分支要剥掉时区；PG 的 timestamptz 要保留时区，否则 asyncpg
    会按本地时间解释。
    """
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    if _resolve(dialect) == SQLITE:
        return value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def for_update_skip_locked(dialect: str | None = None) -> str:
    """行锁。SQLite 没有，返回空串（单写者，认领仍靠 UPDATE 的原子性）。"""
    if _resolve(dialect) == SQLITE:
        return ""
    return "FOR UPDATE SKIP LOCKED"


def epoch_seconds(column: str, dialect: str | None = None) -> str:
    """把时间列转成 Unix 秒，用于算「还剩多久」。"""
    if _resolve(dialect) == SQLITE:
        return f"strftime('%s', {column})"
    return f"EXTRACT(EPOCH FROM {column})"


def ilike(column: str, param: str, dialect: str | None = None) -> str:
    """大小写不敏感匹配。"""
    if _resolve(dialect) == SQLITE:
        return f"LOWER({column}) LIKE LOWER({param})"
    return f"{column} ILIKE {param}"


def greatest(left: str, right: str, dialect: str | None = None) -> str:
    """两个值的较大者。SQLite 没有 ``GREATEST``，标量 ``MAX(a, b)`` 等价。"""
    if _resolve(dialect) == SQLITE:
        return f"MAX({left}, {right})"
    return f"GREATEST({left}, {right})"


def cast(expr: str, kind: str, dialect: str | None = None) -> str:
    """显式类型强转。

    asyncpg 推断不出 NULL 参数的类型，PG 侧必须写；SQLite 侧同样写 CAST，
    只是类型名换成本地可用的（UUID 在 SQLite 里没有，落 TEXT）。
    """
    pg_type, sqlite_type = _CAST_TYPES[kind]
    if _resolve(dialect) == SQLITE:
        return f"CAST({expr} AS {sqlite_type})"
    return f"CAST({expr} AS {pg_type})"


def trim_chars(dialect: str | None = None) -> str:
    """``str.strip()`` 去掉的那套**ASCII** 空白：空格、``\\t``、``\\n``、``\\r``、``\\f``、``\\v``。

    PG 写 ``E'...'``（转义串）；SQLite 既没有 ``E''`` 也没有反斜杠转义，用 ``char()`` 拼。

    **与移植前的判据差在全角空格上**（实测，不是推测）：移植前的
    ``regexp_replace(x, '^\\s+|\\s+$', '', 'g')`` 里的 ``\\s`` 认哪些字符跟服务器
    locale 走，本库上它把 U+3000 算空白；这套显式集合只认上面六个。真库 1752 块上没有
    「只有 U+3000」的正文，所以线上判据不变；Python 的 ``strip()`` 倒是认 U+3000 与
    NBSP，那是这条判据本来就没覆盖的一半，不是这次换来的。
    """
    if _resolve(dialect) == SQLITE:
        return "' '||char(9)||char(10)||char(11)||char(12)||char(13)"
    return "E' \\t\\n\\r\\f\\v'"


def has_text(column: str, dialect: str | None = None) -> str:
    """``column`` 去掉首尾空白后仍有内容（布尔谓词）。

    与 ``services/file_points_service._load_chunks`` 里的 ``content.strip()`` 是**同一件事**：
    两条判据必须等价，不一致的表现是「扫描件被判成有文字，白烧一次模型调用」。谁要改
    其中一侧，另一侧必须跟着改。用 ``trim(x, chars)`` 而不是正则：SQLite 没有
    ``regexp_replace``，而 ``trim`` 两边的空白集合是同一份（``trim_chars``）。
    """
    return f"trim({column}, {trim_chars(dialect)}) <> ''"


def json_array_contains(column: str, value: str, dialect: str | None = None) -> str:
    """JSON 数组 ``column`` 里有没有 ``value``（布尔谓词，用在 ``CASE WHEN`` 里）。

    PG 的 ``column @> jsonb_build_array(value)`` 与 SQLite 的 ``json_each`` 是同一件事：
    只判「这个标量在数组里出现过」，不关心位置与重复。
    """
    if _resolve(dialect) == SQLITE:
        return f"EXISTS (SELECT 1 FROM json_each({column}) v WHERE v.value = {value})"
    return (
        f"EXISTS (SELECT 1 FROM jsonb_array_elements_text({column}) v"
        f" WHERE v = {value})"
    )


def json_array_append(column: str, value: str, dialect: str | None = None) -> str:
    """把 ``value`` 追加到 JSON 数组 ``column`` 末尾（返回新数组，不写行）。

    SQLite 的 ``json_insert(x, '$[#]', v)`` 与 PG 的 ``x || jsonb_build_array(v)``
    都是「追加一个元素」；两侧都要求 ``column`` 是数组（``[]`` 的默认值保证了这点）。
    """
    if _resolve(dialect) == SQLITE:
        return f"json_insert({column}, '$[#]', {value})"
    return f"{column} || jsonb_build_array({value})"


def advisory_xact_lock(param: str = ":key", dialect: str | None = None) -> str:
    """按 ``param`` 取一把**事务级**锁（提交/回滚时自动释放，进程崩了不留死锁）。

    SQLite 单写者，靠事务串行，不需要跨进程锁：返回一条空转语句。调用方照旧传
    ``{"key": ...}``——纯文本语句多收一个参数是允许的（SQLAlchemy 只编译语句里
    出现过的占位符）。
    """
    if _resolve(dialect) == SQLITE:
        return "SELECT 1"
    return f"SELECT pg_advisory_xact_lock(hashtext({param}))"


def pick_one_per(
    source: str,
    columns: str,
    partition_by: str,
    order_by: str,
    dialect: str | None = None,
) -> str:
    """每个 ``partition_by`` 组合只留一行，留哪一行由 ``order_by`` 决定。

    返回的是**整条 SELECT**，不是一个子句。两种形态的差别不只在写法上：PG 有
    ``DISTINCT ON``，一行写完；SQLite 没有对应物，要先算出窗口序号、再在外面套
    一层过滤，语句因此多一层子查询。只返回子句的话，调用方得自己写那层嵌套，
    等于把方言知识又搬回仓库。

    ``source`` 必须是表名或 CTE 名（SQLite 分支要写 ``{source}.*``）。``columns``
    是外层要的那几列，两个分支同一份文本，所以结果集的列与顺序两边一致。

    ``order_by`` 必须**唯一确定**一行：两种形态在并列时取哪一行都是未定义的，
    片段不管这件事，调用方把最终排序键（如 ``c.id``）写在 ``order_by`` 的最后一位。
    """
    ordered = f"{partition_by}, {order_by}"
    if _resolve(dialect) == SQLITE:
        return (
            f"SELECT {columns} FROM ("
            f"SELECT {source}.*, "
            f"ROW_NUMBER() OVER (PARTITION BY {partition_by} ORDER BY {order_by}) AS _pick "
            f"FROM {source}"
            f") _picked WHERE _pick = 1 ORDER BY {ordered}"
        )
    return f"SELECT DISTINCT ON ({partition_by}) {columns} FROM {source} ORDER BY {ordered}"
