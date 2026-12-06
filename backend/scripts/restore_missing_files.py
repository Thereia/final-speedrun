
from __future__ import annotations

import argparse
import asyncio
import hashlib
import pathlib
import shutil
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

CHUNK = 1 << 20


def sha256_of(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(CHUNK), b""):
            digest.update(block)
    return digest.hexdigest()


def index_sources(roots: list[pathlib.Path]) -> dict[str, pathlib.Path]:
    index: dict[str, pathlib.Path] = {}
    for root in roots:
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            try:
                index.setdefault(sha256_of(path), path)
            except OSError as exc:
                print(f"  跳过（读不了）：{path}：{exc}")
    return index


async def fetch_missing(dry_run: bool) -> list[dict]:
    from sqlalchemy import text

    from storage.database import close_db, get_session

    try:
        async with get_session() as session:
            rows = (
                await session.execute(
                    text(
                        "SELECT id, user_id, original_filename, file_path, sha256 "
                        "FROM files ORDER BY created_at"
                    )
                )
            ).mappings().all()
    finally:
        await close_db()

    missing = [dict(row) for row in rows if not pathlib.Path(dict(row)["file_path"]).exists()]
    print(f"files 行 {len(rows)} 条，磁盘上缺 {len(missing)} 条")
    return missing


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", action="append", default=[], help="原始资料目录，可给多次")
    parser.add_argument("--dry-run", action="store_true", help="只报告，不写盘")
    args = parser.parse_args()

    missing = asyncio.run(fetch_missing(args.dry_run))
    if not missing:
        print("没有缺失，无需恢复")
        return 0

    roots = [pathlib.Path(item) for item in args.source]
    index: dict[str, pathlib.Path] = {}
    if roots:
        print(f"索引 {len(roots)} 个源目录…")
        index = index_sources(roots)
        print(f"  命中哈希 {len(index)} 个")

    restored = unmatched = 0
    for row in missing:
        target = pathlib.Path(row["file_path"])
        source = index.get(row["sha256"])
        label = f"{row['original_filename']} -> {target}"
        if source is None:
            unmatched += 1
            print(f"  找不到源文件：{label}")
            continue
        print(f"  {'[dry]' if args.dry_run else '[copy]'} {label}  ←  {source}")
        if args.dry_run:
            restored += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if sha256_of(target) != row["sha256"]:
            print(f"  !! 拷贝后哈希不一致，删掉：{target}")
            target.unlink(missing_ok=True)
            unmatched += 1
            continue
        restored += 1

    print(f"\n{'可恢复' if args.dry_run else '已恢复'} {restored} 个，缺源文件 {unmatched} 个")
    return 0 if unmatched == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
