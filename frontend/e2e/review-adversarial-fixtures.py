"""生成破坏性测试用的文件样本（只写 _data 目录，不碰被测代码/数据库）。"""
import os
import random
import zipfile

from docx import Document

OUT = r"E:\code\final-speedrun\frontend\shots\review-adversarial\_data\fixtures"
os.makedirs(OUT, exist_ok=True)


def p(name):
    return os.path.join(OUT, name)


# 1. 合法 docx：内容足够切块
doc = Document()
doc.add_heading("负载均衡测试文档", 0)
for i in range(30):
    doc.add_paragraph(f"第 {i + 1} 段：反向代理、一致性哈希与最少连接调度是常见的负载均衡算法。")
doc.save(p("valid.docx"))

# 2. 随机字节改名 docx（损坏）
with open(p("corrupt.docx"), "wb") as f:
    f.write(bytes(random.getrandbits(8) for _ in range(20000)))

# 3. 合法 zip 改名 pdf
with zipfile.ZipFile(p("zip-renamed.pdf"), "w") as z:
    z.writestr("hello.txt", "this is a zip, not a pdf")

# 4. 0 字节
open(p("empty.pdf"), "wb").close()
open(p("empty.docx"), "wb").close()

# 5. 合法 PDF 的头部但内容被截断（模拟下载中断）
with open(p("truncated.pdf"), "wb") as f:
    f.write(b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")

# 6. 大文件：50MB 随机字节；20MB 以内再留一份，便于分别观察
big = p("huge-50mb.pdf")
with open(big, "wb") as f:
    for _ in range(50):
        f.write(bytes(random.getrandbits(8) for _ in range(1024 * 1024)))

# 7. 文件名载荷（内容复用合法 zip，避免解析耗时）
open(p("traversal-name.txt"), "w").write("x")

for name in sorted(os.listdir(OUT)):
    print(name, os.path.getsize(p(name)))
