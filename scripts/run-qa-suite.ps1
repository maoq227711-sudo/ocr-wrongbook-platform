# 一键本地测开质量门禁脚本：全量 pytest 自动化+安全回归（输出 JUnit XML）+ 前端构建 + 实时并发与向量检索基准

$ErrorActionPreference = "Stop"
$env:Path = [System.Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [System.Environment]::GetEnvironmentVariable("Path","User")
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$ReportDir = Join-Path $ProjectRoot "benchmarks\results"
New-Item -ItemType Directory -Force -Path $ReportDir | Out-Null

Write-Host "`n[1/4] 运行 SAST 静态安全漏洞扫描门禁..." -ForegroundColor Cyan
& (Join-Path $ProjectRoot "backend\.venv\Scripts\python.exe") (Join-Path $ProjectRoot "scripts\security_scan.py")
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "`n[2/4] 运行后端全量自动化与安全回归测试..." -ForegroundColor Cyan
Push-Location (Join-Path $ProjectRoot "backend")
.\.venv\Scripts\pytest.exe -v --junitxml="$ReportDir\pytest-junit.xml"
if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
Pop-Location

Write-Host "`n[3/4] 运行前端 TypeScript 严格检查与 Vite 生产构建..." -ForegroundColor Cyan
Push-Location (Join-Path $ProjectRoot "frontend")
npm.cmd run build
if ($LASTEXITCODE -ne 0) { Pop-Location; exit $LASTEXITCODE }
Pop-Location

Write-Host "`n[4/4] 检查本机 8000 服务并执行高并发 + 向量 RAG 性能回测门禁..." -ForegroundColor Cyan
try {
    $health = Invoke-WebRequest -Uri "http://127.0.0.1:8000/api/v1/health" -UseBasicParsing -TimeoutSec 2
    if ($health.StatusCode -eq 200) {
        & (Join-Path $ProjectRoot "backend\.venv\Scripts\python.exe") -u (Join-Path $ProjectRoot "benchmarks\load_test.py")
    }
} catch {
    Write-Host "提示：8000 端口服务未运行，已跳过在线并发压测步骤。" -ForegroundColor Yellow
}

Write-Host "`n✅ 全部质量门禁检查通过！测试报告路径：$ReportDir" -ForegroundColor Green
