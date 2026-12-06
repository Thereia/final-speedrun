
from __future__ import annotations

import asyncio
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import text

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from modules.files.points import BATCH_CHAR_BUDGET, MAX_BATCHES, POINTS_PER_FILE, _merge_across_batches, _normalize_file_points, _plan_batches
from modules.quiz.generation import SAMPLED_SEGMENTS, _render_extraction_prompt
from storage.database import get_session  # noqa: E402

TARGETS = (
    ("57 页课件", "count(DISTINCT c.page_number) = 57", {}),
    ("441 页教材", "max(c.page_number) = 441", {}),
    (
        "无结构 PDF",
        "f.original_filename like :pattern",
        {"pattern": "%期中试卷%"},
    ),
)


@dataclass
class Report:
    label: str
    file_id: str
    filename: str
    chunks: int
    chars: int
    page_min: int | None
    page_max: int | None
    pages_with_text: int
    sections: int
    batches: int
    truncated: bool
    points: int
    point_pages: int
    point_page_min: int | None
    point_page_max: int | None
    point_sections: int
    fragments: int


def _stub_payload(prompt: str) -> dict:
    pattern = re.compile(
        r"\[片段 (\d+)\] [^\n]*\n(.*?)(?=\n\n\[片段 |\n\n请提取|\Z)", re.DOTALL
    )
    points: list[dict] = []
    for match in pattern.finditer(prompt):
        number = int(match.group(1))
        body = " ".join(match.group(2).split())
        name = body[:15] or f"片段{number}"
        for slot in (1, 2):
            points.append(
                {"fragment": number, "point": name if slot == 1 else f"{name}·{slot}"}
            )
    return {"knowledge_points": points}


async def _pick_one(session, having: str, params: dict) -> dict | None:
    sql = f"""
        SELECT f.id, f.original_filename, count(c.id) AS chunks,
               coalesce(sum(length(c.content)), 0) AS chars
        FROM files f
        JOIN chunks c ON c.file_id = f.id
             AND c.content IS NOT NULL AND length(btrim(c.content)) > 0
        GROUP BY f.id, f.original_filename
        HAVING {having}
        ORDER BY count(c.id) DESC
        LIMIT 1
    """
    row = (await session.execute(text(sql), params)).first()
    if row is None:
        return None
    return {"file_id": str(row[0]), "filename": row[1], "chunks": row[2], "chars": row[3]}


async def _load_chunks(session, file_id: str) -> list[dict]:
    rows = (
        await session.execute(
            text(
                """
                SELECT c.id, c.file_id, c.chunk_index, c.content, c.page_number,
                       c.section_idx, c.heading_path, f.original_filename AS doc_title
                FROM chunks c
                JOIN files f ON f.id = c.file_id
                WHERE c.file_id = :file_id
                  AND c.content IS NOT NULL
                ORDER BY c.chunk_index, c.id
                """
            ),
            {"file_id": file_id},
        )
    ).mappings().all()
    return [dict(row) for row in rows if (row["content"] or "").strip()]


async def _measure(session, label: str, having: str, params: dict) -> Report | None:
    picked = await _pick_one(session, having, params)
    if picked is None:
        return None
    chunks = await _load_chunks(session, picked["file_id"])

    plan = _plan_batches(chunks)
    collected: list[dict] = []
    fragments = 0
    for _, batch in plan.batches:
        mode = (
            "section"
            if any((chunk.get("heading_path") or "").strip() for chunk in batch)
            else "material"
        )
        prompt = _render_extraction_prompt(batch, mode=mode)
        fragments += len(re.findall(r"\[片段 \d+\] ", prompt))
        collected.extend(_normalize_file_points(_stub_payload(prompt), batch))

    kept = _merge_across_batches(collected)[:POINTS_PER_FILE]
    pages = [chunk.get("page_number") for chunk in chunks]
    real_pages = [page for page in pages if page is not None]

    return Report(
        label=label,
        file_id=picked["file_id"],
        filename=picked["filename"],
        chunks=len(chunks),
        chars=sum(len(chunk.get("content") or "") for chunk in chunks),
        page_min=min(real_pages) if real_pages else None,
        page_max=max(real_pages) if real_pages else None,
        pages_with_text=len(set(real_pages)),
        sections=len({chunk.get("section_idx") for chunk in chunks} - {None}),
        batches=plan.total,
        truncated=plan.truncated,
        points=len(kept),
        point_pages=len({point["page"] for point in kept if point["page"] is not None}),
        point_page_min=min(
            [point["page"] for point in kept if point["page"] is not None], default=None
        ),
        point_page_max=max(
            [point["page"] for point in kept if point["page"] is not None], default=None
        ),
        point_sections=len(
            {point["section_idx"] for point in kept if point["section_idx"] is not None}
        ),
        fragments=fragments,
    )


def _print(reports: list[Report]) -> None:
    print()
    print("Q2 取证（真实语料 + 替身模型；只读，不写缓存）")
    print("=" * 112)
    header = (
        f"{'语料':<12}{'块':>5}{'字':>8}{'批':>4}{'片段':>6}{'条':>5}"
        f"{'点覆盖页':>9}{'正文页':>8}{'页范围':>12}{'截断':>5}{'节':>4}"
    )
    print(header)
    print("-" * 112)
    for report in reports:
        span = (
            f"{report.page_min}..{report.page_max}"
            if report.page_min is not None
            else "无页"
        )
        print(
            f"{report.label:<12}{report.chunks:>5}{report.chars:>8}{report.batches:>4}"
            f"{report.fragments:>6}{report.points:>5}{report.point_pages:>9}"
            f"{report.pages_with_text:>8}{span:>12}"
            f"{('是' if report.truncated else '否'):>5}{report.sections:>4}"
        )
    print("=" * 112)


def _verdict(reports: list[Report]) -> bool:
    ok = True
    for report in reports:
        print(f"\n{report.label}（{report.filename}）id={report.file_id[:8]}")
        span_low, span_high = report.point_page_min, report.point_page_max
        span_text = (
            f"{span_low}..{span_high}" if span_low is not None else "无页"
        )
        print(f"  条目数 {report.points}（批 {report.batches}，片段 {report.fragments}）")
        if report.label.startswith("57"):
            enough = report.points >= 9
            print(f"  §6-1 条目数 ≥ 9：{report.points}（{'是' if enough else '否'}）")
            ok = ok and enough
        if report.page_min is not None and span_low is not None:
            full = report.page_max - report.page_min
            covered = span_high - span_low
            ratio = covered / full if full else 1.0
            spread = ratio >= 0.8
            print(
                f"  §6-2 页码跨度 {span_text}（全文 {report.page_min}..{report.page_max}，"
                f"占 {ratio:.0%}；≥80% ？{'是' if spread else '否'}）"
            )
            ok = ok and spread
        covered_ratio = (
            report.point_pages / report.pages_with_text
            if report.pages_with_text
            else 0
        )
        print(
            f"  参考：命中 {report.point_pages}/{report.pages_with_text} 个有正文的页"
            f"（{covered_ratio:.0%}）"
        )
        capped = report.batches <= MAX_BATCHES
        print(f"  批数 {report.batches}/{MAX_BATCHES}（未超？{'是' if capped else '否'}）")
        ok = ok and capped
        if report.truncated:
            print("  注意：已按 10 批上限截断，覆盖是**有条件**的")
    print(
        f"\n对照：改造前每份文件按页码抽 {SAMPLED_SEGMENTS} 段，"
        f"每段最多 2 个点 ⇒ 最多 10 条、只覆盖 {SAMPLED_SEGMENTS} 页。"
    )
    print(
        f"分批判据：每批约 {BATCH_CHAR_BUDGET} 字，每批最多 6 个点，"
        f"每文件最多 {POINTS_PER_FILE} 个点。"
    )
    return ok


async def main() -> None:
    reports: list[Report] = []
    async with get_session() as session:
        for label, having, params in TARGETS:
            report = await _measure(session, label, having, params)
            if report is None:
                print(f"[跳过] 库里找不到「{label}」（条件：{having}）")
                continue
            reports.append(report)

    if not reports:
        print("三份语料一份都没找到，取证无法进行。")
        return

    _print(reports)
    ok = _verdict(reports)
    print(f"\n结论：{'全部判据通过' if ok else '有判据未通过'}")


if __name__ == "__main__":
    asyncio.run(main())
