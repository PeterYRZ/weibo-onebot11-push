# Windows 手动运行一次(可附加 --dry-run / --verbose 等参数)
# 用法: powershell -ExecutionPolicy Bypass -File scripts\run.ps1 [--dry-run]
$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
$Config = Join-Path $ProjectDir "config.toml"
$Py = Join-Path $ProjectDir ".venv\Scripts\python.exe"

if (Test-Path $Py) {
    & $Py -m weibo_qq_webhook --config $Config @args
} else {
    # venv 不存在时回退 uv(可能还没跑 setup_windows.ps1)
    Push-Location $ProjectDir
    try { uv run python -m weibo_qq_webhook --config $Config @args }
    finally { Pop-Location }
}
exit $LASTEXITCODE
