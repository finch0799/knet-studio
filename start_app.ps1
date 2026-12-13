# -*- coding: utf-8 -*-
<#
.SYNOPSIS
    knet-agent 一键启动脚本（Windows PowerShell 5.1 / PowerShell 7 均可）。

.DESCRIPTION
    自动优先使用本机 DSH 运行时 Python 3.12，其次系统 python / py -3，
    启动 server/app.py，并提示访问地址 http://127.0.0.1:8765 。

.PARAMETER BindHost
    监听地址，默认 127.0.0.1（只允许本机访问）。

.PARAMETER Port
    监听端口，默认 8765。

.PARAMETER OpenBrowser
    启动后自动打开浏览器。

.EXAMPLE
    .\start_app.ps1
    .\start_app.ps1 -Port 8766 -OpenBrowser
#>
param(
    [string]$BindHost = "127.0.0.1",
    [int]$Port = 8765,
    [switch]$OpenBrowser
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
try {
    [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
    $OutputEncoding = [System.Text.UTF8Encoding]::new()
} catch {
    # 旧版控制台不支持时保持原编码，不影响启动
}

$candidates = @(
    (Join-Path $env:USERPROFILE ".dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Python\Python311\python.exe"),
    "C:\Python312\python.exe",
    "C:\Python311\python.exe"
)

$python = $null
$pythonArgs = @()
foreach ($candidate in $candidates) {
    if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        $python = $candidate
        break
    }
}

if (-not $python) {
    $command = Get-Command python -ErrorAction SilentlyContinue
    if ($command -and $command.Source) {
        $python = $command.Source
    }
}
if (-not $python) {
    $command = Get-Command python3 -ErrorAction SilentlyContinue
    if ($command -and $command.Source) {
        $python = $command.Source
    }
}
if (-not $python) {
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py -and $py.Source) {
        $python = $py.Source
        $pythonArgs = @("-3")
    }
}

if (-not $python) {
    Write-Host "[knet-agent] 未找到 Python 3。" -ForegroundColor Red
    Write-Host "请安装 Python 3.12+，或把 python.exe 加入 PATH 后重试。" -ForegroundColor Yellow
    exit 1
}

$versionText = & $python @pythonArgs -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}')" 2>$null
if ($LASTEXITCODE -ne 0 -or -not $versionText) {
    Write-Host "[knet-agent] Python 无法执行：$python" -ForegroundColor Red
    exit 1
}
$major = [int](($versionText -split '\.')[0])
if ($major -lt 3) {
    Write-Host "[knet-agent] 需要 Python 3，检测到 $versionText" -ForegroundColor Red
    exit 1
}

$url = "http://${BindHost}:${Port}"
Write-Host ""
Write-Host "================================================================" -ForegroundColor Cyan
Write-Host "  knet · Agent 驱动的树网知识学习系统" -ForegroundColor Cyan
Write-Host "  Python : $python ($versionText)" -ForegroundColor Gray
Write-Host "  目录   : $Root" -ForegroundColor Gray
Write-Host "  访问   : $url" -ForegroundColor Green
Write-Host "  提示   : 首次启动会自动创建 workspace/knet_agent.db 与 config.json" -ForegroundColor Gray
Write-Host "  停止   : Ctrl+C" -ForegroundColor Gray
Write-Host "================================================================" -ForegroundColor Cyan
Write-Host ""

if ($OpenBrowser) {
    Start-Process $url | Out-Null
}

if ($pythonArgs.Count -gt 0) {
    & $python @pythonArgs "server/app.py" --host $BindHost --port $Port
} else {
    & $python "server/app.py" --host $BindHost --port $Port
}
exit $LASTEXITCODE
