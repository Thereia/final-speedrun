"""023_page_images：PDF 每页里的图存哪（一张新表 + files 一列，纯加法，可重复执行）。

## 做什么

| 对象 | 说明 |
|---|---|
| 表 `page_images` | 一行 = 一份文件某一页里的某一张图，主键 `(file_id, page_number, image_index)` |
| 索引 `ix_page_images_file` | 查「这份文件哪些页有图」走它（单表聚合） |
| 列 `files.image_extraction_version` | NULL = 没抽过（老数据），1 = 按 S2 的抽法抽过 |

## 为什么不给 chunks 加列

图像型页（教材 432/441 页）今天切出 **0 块**，`chunks` 上没有行可以挂 `image_count`——
而那正是「这一页有图」唯一有价值的页。一页还可能有多块，同一个数字写进每一块会重复计数。
所以图属于（文件, 页），不挂 chunk。

## 为什么 `image_extraction_version` 允许 NULL

「没抽过」与「抽过、这页就是没图」是两件事，和 021 的 `structure_source` 同一个理由。
少了它，读侧没法区分「这份 441 页的书真没图」和「这份书没做过这件事」，UI 会拿
「0 张图」撒谎。

## 为什么 `page_images` 没有 id / created_at

自然键就是主键，没有别的地方按 id 取图；`created_at` 没有读侧，文件行本来就有时间。
索引名与 `models.py` 的 `Index("ix_page_images_file", ...)` 逐字一致：老库走迁移、
新库走 `create_all`，两条路必须得到同一个名字。

## 为什么存 `source_width/source_height`

`width/height` 存的是**落盘**尺寸（长边 >512 已被 clamp）。源分辨率信息一旦丢了，
「哪些该重抽高清」就筛不出来。这两列是纯元数据、零渲染成本。

## 部署顺序

先跑 023，再起新代码。`models.py` 里有的表/列、库里没有，任何 `SELECT page_images` /
`SELECT files` 都会 `UndefinedTable` / `UndefinedColumn`；`create_all` 只补表不补列。

## 幂等性

`CREATE TABLE / INDEX IF NOT EXISTS` + `ADD COLUMN IF NOT EXISTS`，重复执行是 no-op；
不删列、不改类型、不写一行数据、不回填老文件（重切归 S4）。

用法（先备份，再执行）：

    cd backend
    .venv\\Scripts\\python.exe migrations/023_page_images.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import structlog
from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from storage.database import get_session  # noqa: E402

logger = structlog.get_logger()

# 建表语句：列顺序与 models.PageImage 一致，便于两边对照着读
CREATE_PAGE_IMAGES = """
CREATE TABLE IF NOT EXISTS page_images (
    file_id       uuid    NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    page_number   integer NOT NULL,
    image_index   smallint NOT NULL,
    width         smallint NOT NULL,
    height        smallint NOT NULL,
    source_width  integer NOT NULL,
    source_height integer NOT NULL,
    bytes         integer NOT NULL,
    ext           varchar(10) NOT NULL,
    source        varchar(16) NOT NULL,
    PRIMARY KEY (file_id, page_number, image_index)
)
"""

CREATE_PAGE_IMAGES_INDEX = (
    "CREATE INDEX IF NOT EXISTS ix_page_images_file"
    " ON page_images (file_id, page_number)"
)

ADD_IMAGE_EXTRACTION_VERSION = (
    "ALTER TABLE files ADD COLUMN IF NOT EXISTS image_extraction_version smallint"
)


@dataclass
class MigrationReport:
    executed: bool
    # 本次真正建出来的表 / 索引 / 列（已存在的不算），便于重复执行时肉眼确认幂等
    tables: list[str] = field(default_factory=list)
    indexes: list[str] = field(default_factory=list)
    columns: list[str] = field(default_factory=list)


async def _has_table(session, table: str) -> bool:
    return (
        await session.execute(
            text("SELECT to_regclass(:name)"), {"name": f"public.{table}"}
        )
    ).scalar() is not None


async def _has_column(session, table: str, column: str) -> bool:
    return (
        await session.execute(
            text(
                "SELECT 1 FROM information_schema.columns"
                " WHERE table_name = :table AND column_name = :column"
            ),
            {"table": table, "column": column},
        )
    ).scalar() is not None


async def apply(session_factory=get_session) -> MigrationReport:
    """建表 + 建索引 + 加一列；可重复调用。"""
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _has_table(session, "page_images"):
            report.tables.append("page_images")
        await session.execute(text(CREATE_PAGE_IMAGES))

        if not await _has_table(session, "page_images"):
            # 建表失败（例如没有 files 表）就别往下建索引，报错信息更有指向性
            raise RuntimeError("page_images 建表失败：请先跑 001_notebooks.py")
        index_exists = (
            await session.execute(
                text(
                    "SELECT 1 FROM pg_indexes"
                    " WHERE indexname = 'ix_page_images_file'"
                )
            )
        ).scalar()
        if index_exists is None:
            report.indexes.append("ix_page_images_file")
        await session.execute(text(CREATE_PAGE_IMAGES_INDEX))

        if not await _has_column(session, "files", "image_extraction_version"):
            report.columns.append("files.image_extraction_version")
        await session.execute(text(ADD_IMAGE_EXTRACTION_VERSION))

        await session.commit()

    logger.info("migration_023_completed", **asdict(report))
    return report


def main() -> None:
    report = asyncio.run(apply())
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2))
    print(
        "\n页图两件套已就绪：page_images（file_id + page_number + image_index）与"
        " files.image_extraction_version（老数据留 NULL，不回填）。"
    )


if __name__ == "__main__":
    main()
