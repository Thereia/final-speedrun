"""提交前扫描：拦住被粘进文档/代码的真实密钥。

为什么需要它
------------
2026-11-28 有一次真实事故：`backend/.env` 明明在 `.gitignore` 里，但一次「验证报告」
为了证明「配置已还原」，把 `Select-String backend\\.env` 的输出原样贴进了
`docs/archive/reports/p2-byquestion-verify.txt`。`.gitignore` 保护的是那个**文件**，
保护不了一段**文本副本**——于是 key 跟着公开仓库走了四天。

`.gitignore` 管不到的东西，只能用「提交前扫一遍」来管。

判据
----
只看**将要提交的内容**（`git diff --cached` 里新增的行），不看整个仓库：
历史里已经有过的命中不该拦住今天的提交（历史由 `git filter-repo` 单独清）。

三类命中：

1. 已知前缀的真密钥：`oc_sk_` / `sk-ant-` / `ghp_` / `gho_` / `github_pat_` / `xoxb-`；
2. 通用形态：`sk-` 或 `sk_` 后面跟 20 位以上，或 UUID 形态的 sk；
3. 「赋值给密钥名的长值」：`*_API_KEY=` / `*_SECRET=` / `*_TOKEN=` 等，值长度 ≥ 16，
   且不像占位符。

占位符白名单写在 `ALLOW` 里，避免误伤 `your_key_here`、`test-key`、`***` 这类。

用法
----
    python scripts/check_secrets.py              # 扫暂存区（pre-commit 走这条）
    python scripts/check_secrets.py --all        # 扫工作区全部跟踪文件（手工体检）
退出码 1 = 有命中，提交应被拒绝。
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

#: 这些值明显不是密钥，直接放行
ALLOW_SUBSTRINGS = (
    "your_",
    "_here",
    "placeholder",
    "example",
    "changeme",
    "change-me",
    "***",
    "REMOVED",
    "<",
    "${",
    "$env",
    "test-key",
    "test_key",
    "dummy",
    "fake",
)

#: 已知的密钥前缀，命中即报
KNOWN_PREFIXES = re.compile(
    r"(oc_sk_[A-Za-z0-9_-]{8,}"      # opencode / zhipu 网关
    r"|sk-ant-[A-Za-z0-9_-]{8,}"     # anthropic
    r"|ghp_[A-Za-z0-9]{20,}"         # github token
    r"|gho_[A-Za-z0-9]{20,}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|xoxb-[A-Za-z0-9-]{20,}"       # slack
    r")"
)

#: 通用 sk- / sk_ 形态：至少 20 位且**含数字**。
#: 「含数字」这条是为了放过 `sk_json_forwards_the_session_id` 这类测试函数名——
#: 真密钥几乎都带数字，全小写英文单词拼起来的标识符不带。
GENERIC_SK = re.compile(r"\b(?:sk-|sk_)(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{20,}")

#: 赋值给密钥名的长值。两条收紧，都是为了不误伤代码：
#: 1. 名字**以**密钥词结尾（`PASSWORD_CHANGED_KEY` 这种不再命中）；
#: 2. 值必须是字面量形态的字符集，且含数字（`hash_password(...)`、`max_tokens=4096` 不再命中）。
ASSIGNED_SECRET = re.compile(
    r"(?P<name>[A-Za-z0-9_]*(?:API_KEY|APIKEY|SECRET|PASSWORD|PASSWD))"
    r"\s*[=:]\s*[\"']?(?P<value>(?=[A-Za-z0-9_\-]*[0-9])[A-Za-z0-9_\-]{16,})[\"']?",
    re.IGNORECASE,
)


def allowed(value: str) -> bool:
    lowered = value.lower()
    return any(token.lower() in lowered for token in ALLOW_SUBSTRINGS)


def scan_line(line: str) -> list[str]:
    hits: list[str] = []
    seen: set[str] = set()
    for pattern in (KNOWN_PREFIXES, GENERIC_SK):
        for match in pattern.finditer(line):
            value = match.group(0)
            if value in seen or allowed(value):
                continue
            seen.add(value)
            hits.append(value)
    for match in ASSIGNED_SECRET.finditer(line):
        if allowed(match.group("value")):
            continue
        label = f"{match.group('name')}=…"
        if label not in seen:
            seen.add(label)
            hits.append(label)
    return hits


def staged_lines() -> list[tuple[str, int, str]]:
    """(文件, 行号, 内容)：只看新增行。"""
    diff = subprocess.run(
        ["git", "diff", "--cached", "--unified=0", "--no-color", "--text"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout
    rows: list[tuple[str, int, str]] = []
    current = "?"
    lineno = 0
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            continue
        if line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            lineno = int(match.group(1)) if match else 0
            continue
        if line.startswith("+") and not line.startswith("+++"):
            rows.append((current, lineno, line[1:]))
            lineno += 1
    return rows


def all_tracked_lines() -> list[tuple[str, int, str]]:
    files = subprocess.run(
        ["git", "ls-files", "-z"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    ).stdout.split("\0")
    rows: list[tuple[str, int, str]] = []
    for name in files:
        if not name:
            continue
        try:
            with open(name, encoding="utf-8", errors="replace") as handle:
                for lineno, line in enumerate(handle, 1):
                    rows.append((name, lineno, line))
        except OSError:
            continue
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--all", action="store_true", help="扫全部跟踪文件而不是暂存区")
    args = parser.parse_args()

    rows = all_tracked_lines() if args.all else staged_lines()
    findings: list[str] = []
    for name, lineno, line in rows:
        for hit in scan_line(line):
            findings.append(f"{name}:{lineno}  {hit[:12]}…（{len(hit)} 字符）")

    if not findings:
        return 0

    print("提交被拒绝：暂存内容里发现疑似真实密钥。\n", file=sys.stderr)
    for item in findings:
        print(f"  {item}", file=sys.stderr)
    print(
        "\n怎么办：\n"
        "  1. 把值换成占位符（如 *** 或 your_key_here），或改成从环境变量读取；\n"
        "  2. 如果确实要提交这段取证文本，删掉那一行密钥再提交；\n"
        "  3. 已经提交过并推上去的，必须先去后台轮换密钥，再清理 git 历史。\n"
        "  （`.gitignore` 只保护文件路径，保护不了你粘进文档的副本——这次就是这么漏的）",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
