"""本地一键启动：不装 PostgreSQL、不装 Redis、不手写 .env。

做完的事
--------
1. 检查 Python 版本；缺 venv 就建、缺依赖就装
2. 第一次运行时生成 `backend/.env`（SQLite 库 + 内存缓存 + 随机 SECRET_KEY）
   **不写任何模型 key**——那两把由用户在界面上填
3. 前端产物不存在时自动 `pnpm build`（有 pnpm 才做，没有会告诉你怎么办）
4. 起一个进程，浏览器直接打开 http://127.0.0.1:8000

为什么是「一个进程」而不是像 `scripts/dev.ps1` 那样起两个
--------------------------------------------------------
`dev.ps1` 是给开发用的：前端跑 Vite，改代码热更新。
这里是给「拿到就能用」用的：前端构建好由 FastAPI 同源托管，所以只有一个进程、
一个端口、一个 Ctrl+C。

用法
----
    python scripts/local.py            # 或双击根目录的 start-local.cmd
    python scripts/local.py --port 9000
    python scripts/local.py --rebuild-frontend   # 强制重建前端
"""

from __future__ import annotations

import argparse
import os
import secrets
import shutil
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
VENV_PYTHON = (
    BACKEND / ".venv" / "Scripts" / "python.exe"
    if os.name == "nt"
    else BACKEND / ".venv" / "bin" / "python"
)
ENV_FILE = BACKEND / ".env"
DIST_INDEX = BACKEND / "frontend" / "dist" / "index.html"

MIN_PYTHON = (3, 11)

ENV_TEMPLATE = """\
# 由 scripts/local.py 首次运行时生成。改这个文件不会被提交（.gitignore 已排除）。
# 模型 key 不写在这里：启动后在界面「模型设置」里填，存进库。
DATABASE_URL=sqlite+aiosqlite:///./data/local.db
REDIS_URL=memory://
SECRET_KEY={secret}
APP_ENV=development
LOG_LEVEL=INFO
QUIZ_WORKER_ENABLED=true
"""


def say(message: str) -> None:
    print(f"[local] {message}", flush=True)


def fail(message: str, hint: str = "") -> None:
    print(f"\n[local] 失败：{message}", file=sys.stderr, flush=True)
    if hint:
        print(f"[local] {hint}", file=sys.stderr, flush=True)
    raise SystemExit(1)


def check_python() -> None:
    if sys.version_info < MIN_PYTHON:
        fail(
            f"需要 Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} 以上，当前是 "
            f"{sys.version_info.major}.{sys.version_info.minor}",
            "去 python.org 装一个新的，安装时勾选 Add to PATH。",
        )


def ensure_venv() -> Path:
    """没有虚拟环境就建一个。返回该环境里的 python 路径。"""
    if VENV_PYTHON.exists():
        return VENV_PYTHON

    say("第一次运行：创建虚拟环境 backend/.venv")
    subprocess.run([sys.executable, "-m", "venv", str(BACKEND / ".venv")], check=True)
    if not VENV_PYTHON.exists():
        fail("虚拟环境创建失败", "确认 Python 安装完整（要有 venv 模块）。")
    return VENV_PYTHON


def ensure_deps(python: Path) -> None:
    """装依赖。已经装过就跳过——用一条 import 判定，别每次都跑 pip。"""
    probe = subprocess.run(
        [str(python), "-c", "import fastapi, sqlalchemy, aiosqlite, pgvector"],
        capture_output=True,
    )
    if probe.returncode == 0:
        return

    say("安装后端依赖（第一次会慢几分钟）")
    requirements = BACKEND / "requirements.txt"
    subprocess.run(
        [str(python), "-m", "pip", "install", "-q", "-r", str(requirements)], check=True
    )


def ensure_env() -> None:
    """第一次运行写一份本地配置。已有就一个字都不动——那是用户的文件。"""
    if ENV_FILE.exists():
        return
    ENV_FILE.write_text(ENV_TEMPLATE.format(secret=secrets.token_urlsafe(32)), encoding="utf-8")
    say("已生成 backend/.env（SQLite + 内存缓存，随机 SECRET_KEY）")


def frontend_is_stale() -> bool:
    """产物比源码旧吗。

    只看「产物在不在」是不够的：开发机上 `backend/frontend/dist` 可能是几天前的
    一次构建，源码改过之后它还在，于是本地启动会**端着旧界面**跑——曾经就这样
    让「本地免登录」看起来没生效（dist 是 11-28 的，源码是 12-02 的）。
    """
    if not DIST_INDEX.exists():
        return True
    built = DIST_INDEX.stat().st_mtime
    candidates = [
        FRONTEND / "index.html",
        FRONTEND / "vite.config.ts",
        FRONTEND / "package.json",
    ]
    src = FRONTEND / "src"
    if src.is_dir():
        candidates.extend(src.rglob("*"))
    return any(path.is_file() and path.stat().st_mtime > built for path in candidates)


def ensure_frontend(rebuild: bool) -> bool:
    """前端产物缺失或比源码旧就构建。返回是否可用。"""
    if not rebuild and not frontend_is_stale():
        return True
    if rebuild:
        say("按要求重建前端")
    elif DIST_INDEX.exists():
        say("前端产物比源码旧，重新构建")

    pnpm = shutil.which("pnpm")
    if pnpm is None:
        say("没有找到 pnpm，跳过前端构建")
        say("装了 Node 后跑一次：cd frontend && pnpm install && pnpm build")
        say("或者不构建也行——后端接口照常可用，只是没有界面")
        return False

    say("构建前端（第一次会慢一点）")
    install = subprocess.run([pnpm, "install"], cwd=FRONTEND)
    if install.returncode != 0:
        fail("前端依赖安装失败", "在 frontend 目录里手动跑 pnpm install 看具体报错。")

    build = subprocess.run([pnpm, "build"], cwd=FRONTEND)
    if build.returncode != 0:
        fail("前端构建失败", "在 frontend 目录里手动跑 pnpm build 看具体报错。")
    return DIST_INDEX.exists()


def build_env(has_frontend: bool) -> dict[str, str]:
    """子进程的环境。

    本地形态**直接由环境变量钉死**，不去改用户的 `backend/.env`：
    pydantic-settings 里环境变量优先于 `.env`，所以开发机上那份指向
    PostgreSQL / Redis 的 `.env` 不会被这次启动用上，也不会被我们覆盖掉。

    写死的三项各有原因：
    - `DATABASE_URL`：指向 `backend/data/local.db`，绝对路径，跟着 cwd 变不了；
    - `REDIS_URL=memory://`：走进程内替身，不连 6379；
    - `ZHIPU_API_KEY` / `SECRET_KEY`：`Settings` 里是必填字段，缺了会直接报错，
      所以给一个空值/临时值，真正的 key 让用户在界面上填。
    """
    env = os.environ.copy()
    db_path = (BACKEND / "data" / "local.db").as_posix()
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
    env["REDIS_URL"] = "memory://"
    env.setdefault("ZHIPU_API_KEY", "")
    env.setdefault("SECRET_KEY", secrets.token_urlsafe(32))
    env["SERVE_FRONTEND"] = "true" if has_frontend else "false"
    return env


def wait_until_up(url: str, timeout: float = 60.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return True
        except Exception:
            time.sleep(0.4)
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="本地一键启动（SQLite + 内存缓存）")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--rebuild-frontend", action="store_true", help="强制重建前端")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = parser.parse_args()

    check_python()
    python = ensure_venv()
    ensure_deps(python)
    ensure_env()
    has_frontend = ensure_frontend(args.rebuild_frontend)

    env = build_env(has_frontend)

    url = f"http://{args.host}:{args.port}"
    say(f"启动中……界面地址 {url}" if has_frontend else f"启动中……接口地址 {url}/api/health")

    process = subprocess.Popen(
        [
            str(python),
            "-m",
            "uvicorn",
            "main:app",
            "--host",
            args.host,
            "--port",
            str(args.port),
        ],
        cwd=BACKEND,
        env=env,
    )

    try:
        if wait_until_up(f"{url}/api/health"):
            say("已就绪。第一次用请点右上角头像 →「模型设置」填两个 key。")
            if has_frontend and not args.no_browser:
                webbrowser.open(url)
        else:
            say("健康检查没通过，看下面的日志")
        process.wait()
    except KeyboardInterrupt:
        say("正在停止……（会给在跑的出题任务写终态，最多等 10 秒）")
        process.terminate()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
    return process.returncode or 0


if __name__ == "__main__":
    raise SystemExit(main())
