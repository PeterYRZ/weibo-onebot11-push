# Windows 部署机环境准备:Python 环境 + 依赖 + Playwright chromium
# 用法: powershell -ExecutionPolicy Bypass -File scripts\setup_windows.ps1
$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot

Push-Location $ProjectDir
try {
    $uv = Get-Command uv -ErrorAction SilentlyContinue

    Write-Host "[1/3] 安装依赖..."
    if ($uv) {
        uv sync
        if ($LASTEXITCODE -ne 0) { throw "uv sync 失败" }
    } else {
        Write-Host "      未检测到 uv,使用 python venv + pip(editable 模式,代码更新即时生效)"
        if (-not (Test-Path ".venv")) { python -m venv .venv }
        & ".venv\Scripts\python.exe" -m pip install --upgrade pip
        & ".venv\Scripts\python.exe" -m pip install -e .
        if ($LASTEXITCODE -ne 0) { throw "pip install 失败" }
    }

    Write-Host "[2/3] 安装 Playwright chromium(优先国内镜像)..."
    $env:PLAYWRIGHT_DOWNLOAD_HOST = "https://cdn.npmmirror.com/binaries/playwright"
    if ($uv) {
        uv run playwright install chromium
        if ($LASTEXITCODE -ne 0) {
            Write-Host "      镜像失败,回退官方源重试..."
            Remove-Item Env:PLAYWRIGHT_DOWNLOAD_HOST
            uv run playwright install chromium
        }
    } else {
        & ".venv\Scripts\python.exe" -m playwright install chromium
        if ($LASTEXITCODE -ne 0) {
            Write-Host "      镜像失败,回退官方源重试..."
            Remove-Item Env:PLAYWRIGHT_DOWNLOAD_HOST
            & ".venv\Scripts\python.exe" -m playwright install chromium
        }
    }
    if ($LASTEXITCODE -ne 0) { throw "chromium 安装失败" }

    Write-Host ""
    Write-Host "[3/3] 环境就绪。接下来:"
    Write-Host "  1) 登录态:将 weibo_storage_state.json 放到默认位置"
    Write-Host "     (即 $HOME\.crawl4weibo\weibo_storage_state.json)"
    Write-Host "     或在 config.toml 的 [weibo] 里指向它的实际路径"
    Write-Host "  2) 编辑 config.toml:[onebot] 的 target_id(真实 QQ 号/群号)、message_type、token"
    Write-Host "  3) 试运行: scripts\run.ps1 --dry-run"
    Write-Host "  4) 安装定时任务: scripts\install_schtasks.ps1"
    Write-Host ""
    Write-Host "详细步骤见 development\04-deployment.md"
}
finally {
    Pop-Location
}
