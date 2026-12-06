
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
    report = MigrationReport(executed=True)

    async with session_factory() as session:
        if not await _has_table(session, "page_images"):
            report.tables.append("page_images")
        await session.execute(text(CREATE_PAGE_IMAGES))

        if not await _has_table(session, "page_images"):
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
