# 桌面快捷方式一键启动器：自动检测服务状态、必要时初始化并拉起单端口离线服务，随后直接打开浏览器进入平台

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $ProjectRoot "backend"
$DataDir = Join-Path $ProjectRoot "data"
$DbFile = Join-Path $DataDir "app.db"
$VenvPython = Join-Path $BackendDir ".venv\Scripts\python.exe"
$VenvAlembic = Join-Path $BackendDir ".venv\Scripts\alembic.exe"
$AppUrl = "http://127.0.0.1:8000"
$HealthUrl = "$AppUrl/api/v1/health"

function Test-PlatformHealthy {
    try {
        $resp = Invoke-WebRequest -Uri $HealthUrl -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -eq 200)
    } catch {
        return $false
    }
}

# 1. 若平台已在后台运行，直接秒开浏览器进入平台，不重复启动进程
if (Test-PlatformHealthy) {
    Start-Process $AppUrl
    exit 0
}

# 2. 每次启动自动执行幂等数据库迁移（保障版本升级后旧库平滑演进）；仅首次建库时初始化演示数据
$isFirstRun = -not (Test-Path $DbFile)
Push-Location $BackendDir
try {
    & $VenvAlembic upgrade head | Out-Null
    if ($isFirstRun) {
        & $VenvPython scripts\seed.py | Out-Null
    }
} finally {
    Pop-Location
}

# 3. 最小化启动单端口全栈服务（同时承载后端 API 与前端构建页面，关闭任务栏该窗口即可退出服务）
$serverCmd = "`$Host.UI.RawUI.WindowTitle = '轻量OCR错题平台服务（关闭此窗口即停止服务）'; Set-Location '$BackendDir'; & '$VenvPython' -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
Start-Process powershell.exe -WindowStyle Minimized -ArgumentList "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", $serverCmd

# 4. 轮询等待后端就绪（通常 1~2 秒）后自动打开浏览器进入平台
$ready = $false
for ($i = 0; $i -lt 50; $i++) {
    Start-Sleep -Milliseconds 300
    if (Test-PlatformHealthy) {
        $ready = $true
        break
    }
}

Start-Process $AppUrl
if (-not $ready) {
    exit 1
}
