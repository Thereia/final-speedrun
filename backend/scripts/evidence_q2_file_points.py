"""验收证据（Q2）：真实语料上「一份资料能提炼出多少条、覆盖到哪几页」。

## 这份脚本证明什么、不证明什么

**证明**：分批与覆盖这一层的数字。真实的三份语料（57 页课件 / 441 页教材 / 一份无
结构的 PDF）在真实块上会分几批、每批几段、最后落多少条、页码铺开到哪儿、要不要截断。

**不证明**：提炼质量。模型是**替身**（按片段正文头 15 个字造一个点），因为本仓库的
取证一律不调真实 LLM/embedding——那既不可复现，也会把额度烧在取证上。所以这里量的是
「管道能给模型多少次机会、把它的答案留得住多少」，不是「模型答得好不好」。

**只读**：从共享库里读 `chunks`，不写 `file_knowledge_*`、不写任何文件。写进去的话，
这些替身造出来的点会在用户下次真出题时被当成缓存命中，比不取证糟得多。

用法（在 backend/ 下）：

    E:/.../python.exe scripts/evidence_q2_file_points.py
"""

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

from services.file_points_service import (  # noqa: E402
    BATCH_CHAR_BUDGET,
    MAX_BATCHES,
    POINTS_PER_FILE,
    _merge_across_batches,
    _normalize_file_points,
    _plan_batches,
)
from services.quiz_generation_service import (  # noqa: E402
    SAMPLED_SEGMENTS,
    _render_extraction_prompt,
)
from storage.database import get_session  # noqa: E402

# 三份语料按「它是怎么被认出来的」定位，不写死 uuid：换一份库也能跑。
# 每项是 (标签, HAVING 片段, 绑定参数)；HAVING 片段里可以引用聚合函数本身。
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
    """替身模型的一批输出：每个片段 2 个点，名字取该片段正文的头 15 字。

    为什么解析 prompt 而不是直接看 `chunks`：这样顺带验证了渲染出来的片段编号与
    `_normalize_file_points` 的 `fragment` 定位是同一套编号。编错一位，这里的点数会
    立刻掉下来。
    """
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
    """按条件挑一份有正文的文件（同内容去重会留多份，取 chunk 最多的那份）。"""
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
    """三条判据，跟施工单 §6 对得上：条目数、页码**跨度**、批数上限。

    为什么页码看跨度而不是「有正文页的占比」：每批最多 6 个点、模型每片段最多给 2 个，
    所以一批只能覆盖 3 段的页——占比天生上不去，而是不是「只覆盖了前几页」由**跨度**
    决定。占比仍然打出来，因为它是「模型愿不愿意在前面几段挤着答」的直接读数。
    """
    ok = True
    for report in reports:
        print(f"\n{report.label}（{report.filename}）id={report.file_id[:8]}")
        span_low, span_high = report.point_page_min, report.point_page_max
        span_text = (
            f"{span_low}..{span_high}" if span_low is not None else "无页"
        )
        print(f"  条目数 {report.points}（批 {report.batches}，片段 {report.fragments}）")
        if report.label.startswith("57"):
            # 施工单 §6 第 1 条只对「同一份 57 页课件」定 ≥ 9
            enough = report.points >= 9
            print(f"  §6-1 条目数 ≥ 9：{report.points}（{'是' if enough else '否'}）")
            ok = ok and enough
        # §6-2 覆盖：清单的页要横跨全文（不是只有前几页）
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
