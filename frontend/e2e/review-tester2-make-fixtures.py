"""生成 review-tester2 的测试素材（只写测试目录，不碰产品代码/数据库）。

用法： backend/.venv/Scripts/python.exe frontend/e2e/review-tester2-make-fixtures.py
产物： frontend/e2e/_review-tester2-fixtures/
"""
from pathlib import Path
from docx import Document
import pymupdf
import zipfile
import json

OUT = Path(__file__).parent / "_review-tester2-fixtures"
OUT.mkdir(exist_ok=True)

STAMP = "T2MARK"
files = {}


def write_docx(name: str, marker: str, body_lines):
    doc = Document()
    doc.add_heading(f"QA 测试材料 {marker}", level=1)
    doc.add_paragraph(f"唯一标记：{marker}")
    for line in body_lines:
        doc.add_paragraph(line)
    p = OUT / name
    doc.save(p)
    files[name] = {"path": str(p), "size": p.stat().st_size, "marker": marker}
    return p


# A 账号用：两种不同内容，验证跨笔记本去重
write_docx(
    "alpha.docx",
    f"{STAMP}-ALPHA-20261118",
    [
        "Alpha 笔记本专用材料。",
        "规则：实验一占总评 10%，报告 60 分，现场演示 40 分。",
        "迟交每天扣 4 分，最多扣 16 分，超过 5 天记 0 分。",
        "环境：PostgreSQL 16 + pgvector 0.8。",
        "这一段只存在于 Alpha 文件，用来确认检索命中的文件标题。",
    ],
)
write_docx(
    "dedupe.docx",
    f"{STAMP}-DEDUPE-20261118",
    [
        "内容寻址去重专用材料。",
        "规则：实验二占总评 20%，报告 50 分，答辩 50 分。",
        "本段文字在 A 笔记本与 B 笔记本中都应该能检索到。",
        "删除其中一个引用后，另一个引用仍应保留切片与检索能力。",
    ],
)

# 有效 PDF（用 PyMuPDF 生成真实文本层）
pdf = pymupdf.open()
page = pdf.new_page()
page.insert_text((72, 72), f"{STAMP}-PDF-20261118")
page.insert_text((72, 100), "PDF fixture for review-tester2 upload boundaries.")
page.insert_text((72, 128), "Unique marker: T2MARK-PDF-20261118.")
pdf.save(OUT / "valid.pdf")
pdf.close()
files["valid.pdf"] = {"path": str(OUT / "valid.pdf"), "size": (OUT / "valid.pdf").stat().st_size, "marker": f"{STAMP}-PDF"}

# 0 字节
(OUT / "empty.docx").write_bytes(b"")
(OUT / "empty.pdf").write_bytes(b"")
files["empty.docx"] = {"path": str(OUT / "empty.docx"), "size": 0}
files["empty.pdf"] = {"path": str(OUT / "empty.pdf"), "size": 0}

# 随机字节改名 .docx
(OUT / "random.docx").write_bytes(bytes(range(256)) * 40)
files["random.docx"] = {"path": str(OUT / "random.docx"), "size": (OUT / "random.docx").stat().st_size}

# 真 zip 改名 .pdf
with zipfile.ZipFile(OUT / "renamed.pdf", "w") as z:
    z.writestr("readme.txt", "this is a zip, not a pdf")
files["renamed.pdf"] = {"path": str(OUT / "renamed.pdf"), "size": (OUT / "renamed.pdf").stat().st_size}

print(json.dumps(files, ensure_ascii=False, indent=2))
