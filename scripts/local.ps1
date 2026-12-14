#requires -Version 5.1
<#
  jeve-web local process manager (Windows).
  Usage:
    powershell -ExecutionPolicy Bypass -File scripts\local.ps1 start
    powershell -ExecutionPolicy Bypass -File scripts\local.ps1 stop
    powershell -ExecutionPolicy Bypass -File scripts\local.ps1 restart
    powershell -ExecutionPolicy Bypass -File scripts\local.ps1 status
    powershell -ExecutionPolicy Bypass -File scripts\local.ps1 logs
    powershell -ExecutionPolicy Bypass -File scripts\local.ps1 bootstrap
  (ASCII only on purpose: Windows PowerShell 5.1 reads BOM-less files as ANSI.)
#>
param(
    [ValidateSet('start', 'stop', 'restart', 'status', 'logs', 'bootstrap')]
    [string]$Action = 'start'
)

$ErrorActionPreference = 'Stop'

$Root    = Split-Path -Parent $PSScriptRoot
$Py      = Join-Path $Root '.venv\Scripts\python.exe'
$LogDir  = Join-Path $Root 'logs'
$OutLog  = Join-Path $LogDir 'uvicorn.out.log'
$ErrLog  = Join-Path $LogDir 'uvicorn.err.log'

# 端口优先级：JEVE_PORT 环境变量 > .env 的 BASE_URL > 8000。
# 接真实 EVE 登录时 BASE_URL=http://localhost（80），正好跟注册的
# Callback URL http://localhost/callback 对上，不需要额外记参数。
$Port = $null
if ($env:JEVE_PORT) {
    $Port = [int]$env:JEVE_PORT
} else {
    $envFile = Join-Path $Root '.env'
    if (Test-Path $envFile) {
        $line = Get-Content $envFile | Where-Object { $_ -match '^\s*BASE_URL\s*=' } | Select-Object -First 1
        if ($line) {
            $url = ($line -split '=', 2)[1].Trim()
            if ($url -match '^https?://[^:/]+:(\d+)') { $Port = [int]$Matches[1] }
            elseif ($url -match '^https?://') { $Port = 80 }
        }
    }
}
if (-not $Port) { $Port = 8000 }

$Host_   = if ($env:JEVE_HOST) { $env:JEVE_HOST } else { '127.0.0.1' }
$BaseUrl = "http://localhost$(if ($Port -eq 80) { '' } else { ':' + $Port })"

if (-not (Test-Path $Py)) { throw "venv interpreter not found: $Py (create .venv and install requirements.txt first)" }
New-Item -ItemType Directory -Force $LogDir | Out-Null

function Get-Listener {
    Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
}

function Get-Health {
    try {
        $r = Invoke-WebRequest -Uri "$BaseUrl/healthz" -TimeoutSec 5 -UseBasicParsing
        if ($r.StatusCode -eq 200) { return $r.Content }
    } catch { }
    return $null
}

function Start-App {
    if (Get-Listener) { Write-Host "[jeve-web] already running at $BaseUrl"; return }
    $p = Start-Process -FilePath $Py `
        -ArgumentList @('-m', 'uvicorn', 'app.main:app', '--host', $Host_, '--port', "$Port") `
        -WorkingDirectory $Root -WindowStyle Hidden -PassThru `
        -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep -Milliseconds 500
        $h = Get-Health
        if ($h) {
            Write-Host "[jeve-web] started (pid $($p.Id)): $BaseUrl"
            Write-Host "[jeve-web] healthz: $h"
            return
        }
    }
    Write-Warning "start timed out, check log: $ErrLog"
}

function Stop-App {
    $listener = Get-Listener
    if (-not $listener) { Write-Host "[jeve-web] not running"; return }
    $procId = $listener.OwningProcess
    Stop-Process -Id $procId -Force
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 300
        if (-not (Get-Listener)) { Write-Host "[jeve-web] stopped (pid $procId)"; return }
    }
    Write-Warning "port $Port still occupied"
}

function Show-Status {
    $listener = Get-Listener
    $h = Get-Health
    if ($listener -and $h) {
        Write-Host "[jeve-web] running  pid=$($listener.OwningProcess)  $BaseUrl"
        Write-Host "[jeve-web] healthz: $h"
    } else {
        Write-Host "[jeve-web] not running (no listener on port $Port or healthz failed)"
    }
    $db = Join-Path $Root 'data\jeve.db'
    if (Test-Path $db) {
        $mb = [math]::Round((Get-Item $db).Length / 1MB, 2)
        Write-Host "[jeve-web] database: $db ($mb MB)"
    }
}

switch ($Action) {
    'start'   { Start-App }
    'stop'    { Stop-App }
    'restart' { Stop-App; Start-Sleep -Seconds 1; Start-App }
    'status'  { Show-Status }
    'logs'    { Get-Content $ErrLog -Tail 60 -Wait -ErrorAction SilentlyContinue }
    'bootstrap' {
        $env:PYTHONPATH = $Root
        Push-Location $Root
        try { & $Py -m app.bootstrap --mock --price } finally { Pop-Location }
    }
}
