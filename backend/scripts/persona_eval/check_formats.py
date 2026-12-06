"""四种格式各真上传一次，看切块数与结构来源，别只信后缀白名单。

用法：python scripts/persona_eval/check_formats.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from client import Client  # noqa: E402

FIX = Path(__file__).resolve().parents[2] / "tests" / "fixtures"

# 每种格式造一个最小样本（PDF/DOCX 用现成 fixture）
def make_samples(tmp: Path) -> dict[str, Path]:
    md = tmp / "ch3-summary.md"
    md.write_text(
        "# 第 3 章 进程调度\n\n## 3.1 基本概念\n\n周转时间等于完成时刻减到达时刻。\n\n"
        "## 3.2 先来先服务\n\nFCFS 按到达顺序调度，存在护航效应。\n",
        encoding="utf-8",
    )
    txt = tmp / "ch3-notes.txt"
    txt.write_text(
        "第 3 章 进程调度\n周转时间等于完成时刻减到达时刻。\n"
        "带权周转时间等于周转时间除以服务时间。\nFCFS 按到达顺序调度，存在护航效应。\n",
        encoding="utf-8",
    )
    return {
        "PDF": FIX / "os-ch4-deadlock.pdf",
        "DOCX": FIX / "os-ch3-scheduling.docx",
        "Markdown": md,
        "TXT": txt,
    }


def main() -> None:
    tmp = Path(__file__).resolve().parent / "_format_samples"
    tmp.mkdir(exist_ok=True)
    samples = make_samples(tmp)
    client = Client("pref_fmt_check", "Format1234!")
    nb = client.create_notebook("格式检查")
    print(f"{'格式':10}{'文件':28}{'块数':>5}{'结构':>8}  标题")
    for label, path in samples.items():
        try:
            r = client.upload(nb, path)
            print(f"{label:10}{path.name:28}{r['chunk_count']:>5}{'-':>8}  {r['title']}")
        except Exception as exc:  # noqa: BLE001
            print(f"{label:10}{path.name:28}  失败: {exc}")


if __name__ == "__main__":
    main()
