# Windows 安装/卸载「任务计划程序」定时任务(部署机调度,见 02 文档 §7.2)
# 用法:
#   powershell -ExecutionPolicy Bypass -File scripts\install_schtasks.ps1                 # 每 10 分钟
#   powershell -ExecutionPolicy Bypass -File scripts\install_schtasks.ps1 -Interval 5    # 每 5 分钟
#   powershell -ExecutionPolicy Bypass -File scripts\install_schtasks.ps1 -Uninstall     # 卸载
param(
    [int]$Interval = 10,
    [switch]$Uninstall
)
$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $PSScriptRoot
$TaskName = "weibo-qq-webhook"
$Py = Join-Path $ProjectDir ".venv\Scripts\python.exe"
$Config = Join-Path $ProjectDir "config.toml"

if ($Uninstall) {
    schtasks /delete /tn $TaskName /f
    Write-Host "已删除计划任务 $TaskName"
    exit 0
}

if (-not (Test-Path $Py)) {
    Write-Error "未找到 $Py,请先运行 scripts\setup_windows.ps1"
}

$Command = '"' + $Py + '" -m weibo_qq_webhook --config "' + $Config + '"'
schtasks /create /tn $TaskName /tr $Command /sc minute /mo $Interval /f
if ($LASTEXITCODE -ne 0) { throw "schtasks 创建失败(需管理员权限?试以管理员身份运行 PowerShell)" }

Write-Host "已创建计划任务 $TaskName(每 $Interval 分钟)。"
Write-Host "手动触发: schtasks /run /tn $TaskName"
Write-Host "查看状态: schtasks /query /tn $TaskName"
Write-Host "查看日志: $ProjectDir\logs\app.log"
