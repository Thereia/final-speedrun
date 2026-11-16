# 生产单体镜像：Stage 1 构建前端 dist，Stage 2 后端运行时同源托管前端。
# 构建上下文是仓库根目录（docker compose build context: .），因为两个阶段分别要 frontend/ 和 backend/。

# ---------- Stage 1：前端构建 ----------
FROM node:20-alpine AS frontend-builder
WORKDIR /app/frontend

# pnpm-workspace.yaml 必须在 install 之前就位：pnpm 11 用它承载 allowBuilds 白名单
# （esbuild 要执行安装脚本落地平台二进制，vue-demi 要按 Vue 3 切构建产物）。
# 缺失时 pnpm install 以 ERR_PNPM_IGNORED_BUILDS 结束，随后 pnpm run build 的依赖预检直接失败。
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN npm install -g pnpm && pnpm install --frozen-lockfile

# node_modules 由 .dockerignore 排除，这一句只覆盖源码与配置，不会冲掉上一步装好的依赖
COPY frontend/ ./

# vite.config.ts 的 build.outDir 是 ../backend/frontend/dist，相对 /app/frontend 计算，
# 所以产物落在本镜像的 /app/backend/frontend/dist（Stage 2 按这个路径 COPY）
RUN pnpm run build

# ---------- Stage 2：后端运行时 ----------
FROM python:3.11-slim
WORKDIR /app

# 依赖层单独放，改代码不会让 pip 层失效
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# backend/ 的内容即 /app 的内容：main.py 落在 /app/main.py，uvicorn 才能 import main:app
COPY backend/ ./

# 前端产物 → /app/frontend/dist。
# main.py 在 SERVE_FRONTEND=true 时以相对 CWD 的 frontend/dist 挂载 StaticFiles，
# 且 StaticFiles 在 import 期就要求目录存在，因此这一层必须在启动前完成。
COPY --from=frontend-builder /app/backend/frontend/dist ./frontend/dist

# 默认开启前端托管与端口；PORT 由 CMD 读取，compose 可覆盖
ENV SERVE_FRONTEND=true
ENV PORT=8000
EXPOSE 8000

# 用 sh -c 展开 ${PORT}，exec 保证 uvicorn 收到 SIGTERM（docker stop 能优雅退出）
CMD ["sh", "-c", "exec uvicorn main:app --host 0.0.0.0 --port ${PORT}"]
