# Windows 本地轻量模式一键启动脚本（答辩断网 100% 离线兜底方案）
# 用法：在项目根目录运行 `powershell -ExecutionPolicy Bypass -File scripts\dev-start.ps1`

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $ProjectRoot "backend"
$FrontendDir = Join-Path $ProjectRoot "frontend"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$VenvAlembic = Join-Path $BackendDir ".venv\Scripts\alembic.exe"

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  轻量 OCR 试卷识别与错题归集平台 - 本地轻量一键启动" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan

if (-not (Test-Path $VenvPython)) {
    Write-Host "[错误] 未找到后端虚拟环境 $VenvPython，请先按 README.md 安装依赖。" -ForegroundColor Red
    exit 1
}

# 1. 自动执行数据库迁移与幂等演示数据初始化
Write-Host "[1/3] 正在检查数据库迁移与演示数据..." -ForegroundColor Yellow
Push-Location $BackendDir
& $VenvAlembic upgrade head
& $VenvPython scripts\seed.py
Pop-Location

# 2. 启动后端 FastAPI 服务（新开独立终端窗口）
Write-Host "[2/3] 正在启动 FastAPI 后端服务 (http://127.0.0.1:8000)..." -ForegroundColor Yellow
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$BackendDir'; .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000"

# 3. 启动前端 Vite 开发服务（新开独立终端窗口）
Write-Host "[3/3] 正在启动 React 前端工作台 (http://localhost:5173)..." -ForegroundColor Yellow
Start-Process powershell -ArgumentList "-NoExit", "-Command", "cd '$FrontendDir'; npm.cmd run dev"

Write-Host ""
Write-Host "启动指令已下发！请等待 3~5 秒后访问：" -ForegroundColor Green
Write-Host "  前端工作台: http://localhost:5173" -ForegroundColor Green
Write-Host "  后端 Swagger: http://127.0.0.1:8000/docs" -ForegroundColor Green
Write-Host "  演示账号: student1 / teacher1 / admin（密码均为 123456）" -ForegroundColor Green
