# 一键启动开发环境：后端 uvicorn + 前端 Vite，Ctrl+C 一起停。
#
# 不依赖任何 IDE。前置条件（只需做一次）：
#   cd backend;  python -m venv .venv; .venv\Scripts\python -m pip install -r requirements.txt
#   cd frontend; pnpm install
#
# 用法：pwsh -File scripts/dev.ps1   （或右键「使用 PowerShell 运行」）

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$backend = Join-Path $root "backend"
$frontend = Join-Path $root "frontend"
$python = Join-Path $backend ".venv\Scripts\python.exe"

if (-not (Test-Path $python)) {
    throw "找不到 $python。先在 backend 下建 venv 并安装依赖，见 README。"
}
if (-not (Test-Path (Join-Path $frontend "node_modules"))) {
    throw "frontend/node_modules 不存在。先执行：cd frontend; pnpm install"
}

# 端口预检：旧进程没关干净时，Vite 会换到 5174，而这里仍打开 5173——用户看到的是旧代码
foreach ($port in 8000, 5173) {
    $occupied = $false
    try {
        $occupied = [bool](Get-NetTCPConnection -LocalPort $port -State Listen -ErrorAction Stop)
    } catch {
        # 没有 Get-NetTCPConnection 时退回 .NET 探测
        $client = New-Object System.Net.Sockets.TcpClient
        try {
            $client.Connect("127.0.0.1", $port)
            $occupied = $true
        } catch { } finally { $client.Dispose() }
    }
    if ($occupied) {
        throw "端口 $port 已被占用：先关掉旧的 uvicorn / Vite 进程，再重新运行。"
    }
}

Write-Host "启动后端 http://127.0.0.1:8000 ..." -ForegroundColor Cyan
$backendProc = Start-Process -FilePath $python `
    -ArgumentList "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", "8000", "--reload" `
    -WorkingDirectory $backend -NoNewWindow -PassThru

Write-Host "启动前端 http://localhost:5173 ..." -ForegroundColor Cyan
$frontendProc = Start-Process -FilePath "cmd.exe" `
    -ArgumentList "/c", "pnpm", "dev" `
    -WorkingDirectory $frontend -NoNewWindow -PassThru

try {
    # 等后端健康检查通过再开浏览器，避免打开一个连不上的页面
    $healthy = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Seconds 1
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/health" -TimeoutSec 2 -UseBasicParsing
            if ($resp.StatusCode -eq 200) { $healthy = $true; break }
        } catch { }
    }
    if ($healthy) {
        Write-Host "后端就绪，打开 http://localhost:5173" -ForegroundColor Green
        Start-Process "http://localhost:5173"
    } else {
        Write-Host "后端 30 秒内没起来，看上面的输出；前端已在 5173。" -ForegroundColor Yellow
    }

    Write-Host "按 Ctrl+C 停止前后端。" -ForegroundColor DarkGray
    Wait-Process -Id $backendProc.Id, $frontendProc.Id
} finally {
    # 关停宽限期（R4）：先等它自己退出，最多 $grace 秒，仍在才 -Force。
    #
    # 为什么要等：Ctrl+C 会被 PowerShell 发给同一控制台的子进程，uvicorn 收到后走
    # lifespan 收尾，出题 worker 的 drain 最多等 10 秒（把在途管线取消掉并给每张卡
    # 写一个终态）。uvicorn 的 --timeout-graceful-shutdown 管不到这一段——它只
    # await 自己登记的 HTTP 请求任务，而 drain 跑在 lifespan 的 yield 之后。所以
    # 宽限期只能由拉起进程的地方给；上来就 -Force 会把正在写终态的进程掐死，卡片
    # 留在 running，下次启动还要等租约过期才回收。
    $grace = 15
    foreach ($proc in @($backendProc, $frontendProc)) {
        if ($proc -and -not $proc.HasExited) {
            Write-Host "等待进程 $($proc.Id) 自行退出（最多 $grace 秒）..." -ForegroundColor DarkGray
            # 到点会报错，那不是失败，只是「还在跑」：下面用 -Force 兜底
            $proc | Wait-Process -Timeout $grace -ErrorAction SilentlyContinue
        }
    }
    foreach ($proc in @($backendProc, $frontendProc)) {
        if ($proc -and -not $proc.HasExited) {
            Write-Host "进程 $($proc.Id) 还在，强制结束。" -ForegroundColor Yellow
            Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        }
    }
    Write-Host "前后端已停止。" -ForegroundColor DarkGray
}
