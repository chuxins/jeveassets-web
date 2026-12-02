<#
.SYNOPSIS
  Windows 开发机 → GitHub → 服务器 的一键部署。

.DESCRIPTION
  依次做三件事：
    1. 检查工作区有没有未提交的改动（有就拦下来，除非 -Force）
    2. push 到 GitHub（自动绕开失效的 127.0.0.1 代理）
    3. SSH 到服务器执行 deploy.sh（拉取 + 装依赖 + 迁移 + 重启 + 健康检查）

.EXAMPLE
  .\scripts\deploy.ps1
  # 本地已提交、只想推到服务器（不 push）

  .\scripts\deploy.ps1 -SkipPush

.EXAMPLE
  # 先看看服务器上会拉到哪些变更，不动服务
  .\scripts\deploy.ps1 -Check

.NOTES
  服务器上第一次用要跑一次 scripts/adopt-git.sh 把目录交给 git 管。
#>
[CmdletBinding()]
param(
    [switch]$SkipPush,
    [switch]$Check,
    [switch]$Force,
    [string]$Server = 'root@47.108.149.69',
    [string]$KeyPath = "$env:USERPROFILE\.ssh\eve-isk-deploy",
    [string]$Branch = 'main'
)

$ErrorActionPreference = 'Stop'
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot
try {
    function Write-Step($msg) { Write-Host "[deploy] $msg" -ForegroundColor Cyan }
    function Write-Warn($msg) { Write-Host "[deploy] $msg" -ForegroundColor Yellow }
    function Write-Fail($msg) { Write-Host "[deploy] $msg" -ForegroundColor Red }

    # ---- 1. 工作区状态 ----
    $dirty = git status --porcelain
    if ($dirty) {
        if (-not $Force) {
            Write-Fail "工作区有未提交的改动，先 commit 再部署（或用 -Force 忽略）"
            $dirty | Select-Object -First 10 | ForEach-Object { Write-Host "    $_" }
            exit 1
        }
        Write-Warn "工作区有未提交改动，按 -Force 继续（这些改动不会被部署）"
    }

    $head = git log -1 --format='%h %s'
    Write-Step "本地版本 $head"

    # ---- 2. push ----
    if (-not $SkipPush) {
        Write-Step "推送到 GitHub ..."

        # 这台机器的全局 git 配了 http://127.0.0.1:7877 代理，但那个代理
        # 不转发 HTTPS 隧道（报 "Could not connect to server"）。
        # 用 -c 临时清空，不改用户的全局配置。
        $env:GIT_TERMINAL_PROMPT = '0'
        $env:GCM_INTERACTIVE = 'never'

        $pushOut = git -c http.proxy= -c https.proxy= push origin $Branch 2>&1
        $pushCode = $LASTEXITCODE
        $pushOut | Where-Object { $_ } | ForEach-Object { Write-Host "    $_" }

        if ($pushCode -ne 0) {
            Write-Fail "push 失败（exit=$pushCode）"
            exit 1
        }
        Write-Step "push 完成"
    }
    else {
        Write-Step "跳过 push（-SkipPush）"
    }

    # ---- 3. 服务器 ----
    $sshArgs = @('-i', $KeyPath, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15', $Server)

    Write-Step "触发服务器部署 $(if ($Check) { '（只检查）' } else { '' })"
    $remoteCmd = if ($Check) { 'bash /srv/jeve-web/deploy.sh --check' } else { 'bash /srv/jeve-web/deploy.sh' }

    $sshOut = & ssh @sshArgs $remoteCmd 2>&1
    $sshCode = $LASTEXITCODE
    $sshOut | ForEach-Object { Write-Host "    $_" }

    if ($sshCode -ne 0) {
        Write-Fail "服务器部署失败（exit=$sshCode）"
        Write-Warn "回滚：ssh $Server 'cd /srv/jeve-web && git reset --hard $(Get-Content /tmp/jeve-web.last-good) && systemctl restart jeve-web'"
        exit 1
    }

    # ---- 4. 从外网确认 ----
    if (-not $Check) {
        Start-Sleep -Seconds 2
        try {
            $r = Invoke-WebRequest 'https://eve-toolsbot.com/healthz' -UseBasicParsing -TimeoutSec 10
            Write-Step "外网健康检查 $($r.StatusCode)  $($r.Content)"
        }
        catch {
            Write-Warn "外网检查失败（服务器本地检查已通过）：$($_.Exception.Message)"
        }
    }

    Write-Step "完成"
}
finally {
    Pop-Location
}