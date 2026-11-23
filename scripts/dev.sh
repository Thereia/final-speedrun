#!/usr/bin/env bash
# 一键启动开发环境（Git Bash / MSYS）：后端 uvicorn + 前端 Vite，Ctrl+C 一起停。
#
# 前置条件（只需做一次）：
#   cd backend && python -m venv .venv && .venv/Scripts/python -m pip install -r requirements.txt
#   cd frontend && pnpm install
#
# 用法：bash scripts/dev.sh

set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
backend="$root/backend"
frontend="$root/frontend"
python="$backend/.venv/Scripts/python.exe"

if [[ ! -x "$python" ]]; then
  echo "找不到 $python。先在 backend 下建 venv 并安装依赖，见 README。" >&2
  exit 1
fi
if [[ ! -d "$frontend/node_modules" ]]; then
  echo "frontend/node_modules 不存在。先执行：cd frontend && pnpm install" >&2
  exit 1
fi

cleanup() {
  trap - EXIT INT TERM
  [[ -n "${backend_pid:-}" ]] && kill "$backend_pid" 2>/dev/null || true
  [[ -n "${frontend_pid:-}" ]] && kill "$frontend_pid" 2>/dev/null || true
  wait 2>/dev/null || true
}
trap cleanup EXIT INT TERM

# 端口预检：旧进程没关干净时 Vite 会换端口，而浏览器仍指向 5173
for port in 8000 5173; do
  if { exec 3<>"/dev/tcp/127.0.0.1/$port"; } 2>/dev/null; then
    exec 3>&-
    echo "端口 $port 已被占用：先关掉旧的 uvicorn / Vite 进程，再重新运行。" >&2
    exit 1
  fi
done

cd "$backend"
"$python" -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload &
backend_pid=$!

cd "$frontend"
pnpm dev &
frontend_pid=$!

echo "后端 http://127.0.0.1:8000  前端 http://localhost:5173（Ctrl+C 停止）"
wait
