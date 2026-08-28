# Windows 代码更新一条命令:拉取新代码 + 同步依赖
# 用法: powershell -ExecutionPolicy Bypass -File scripts\update_windows.ps1
#
# 日常更新代码其实只需覆盖/拉取文件(项目是 editable 安装,下次任务触发即用新代码);
# 本脚本额外处理 git 拉取与依赖变化(pyproject.toml 改动)时的同步。
$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot

Push-Location $ProjectDir
try {
    if (Test-Path ".git") {
        Write-Host "[1/3] git pull..."
        git pull
        if ($LASTEXITCODE -ne 0) { Write-Warning "git pull 失败(本地有改动?),跳过并继续" }
    } else {
        Write-Host "[1/3] 未检测到 .git,请自行覆盖最新代码文件后重跑本脚本"
    }

    Write-Host "[2/3] 同步依赖..."
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if ($uv) {
        uv sync
        if ($LASTEXITCODE -ne 0) { throw "uv sync 失败" }
    } else {
        & ".venv\Scripts\python.exe" -m pip install -e .
        if ($LASTEXITCODE -ne 0) { throw "pip install -e . 失败" }
    }

    Write-Host "[3/3] 更新完成。"
    Write-Host "  无需改动:计划任务、config.toml、data\weibo.db、登录态"
    Write-Host "  验证: schtasks /run /tn weibo-qq-webhook,然后查看 logs\app.log"
}
finally {
    Pop-Location
}
