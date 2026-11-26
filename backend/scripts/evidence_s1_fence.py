"""验收证据：代码围栏里的 `#` 不被当标题（反例断言）。只打印，不写文件。"""
import re
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from parsers.structure import extract_markdown_sections  # noqa: E402

MD = """# 第3章 词法分析

本章讲两条实现路线。

## 3.1 用工具生成

```bash
# 这不是标题，是 shell 注释
## 这也不是标题
flex -o lex.yy.c lex.l
```

生成版一行代码就够。

## 3.2 手工实现

手工版要自己写状态机。
"""


def main() -> None:
    structure = extract_markdown_sections(MD)
    paths = [section.heading_path for section in structure.sections]
    body = "".join(section.text for section in structure.sections)
    naive = [
        line for line in MD.splitlines() if re.match(r"^ {0,3}#{1,6}\s+", line)
    ]

    print("我们的提取器（跳过围栏）:")
    for path in paths:
        print("  -", path)
    print("\n朴素匹配 every-line-^#{1,6}:")
    for line in naive:
        print("  !", line)

    print(
        "\n反例断言 1（围栏里的 # 没进 heading_path）:",
        not any("这不是标题" in path or "这也不是标题" in path for path in paths),
    )
    print(
        "反例断言 2（围栏内容当正文，一个字不少）:",
        all(
            fragment in body
            for fragment in (
                "# 这不是标题，是 shell 注释",
                "## 这也不是标题",
                "flex -o lex.yy.c lex.l",
            )
        ),
    )
    print(
        "反例断言 3（朴素匹配会多出的假标题数）:",
        len(naive) - len(paths),
    )


if __name__ == "__main__":
    main()
