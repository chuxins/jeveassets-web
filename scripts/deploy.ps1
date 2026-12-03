<#
.SYNOPSIS
  Windows 开发机 → GitHub → 服务器 的一键部署。

.DESCRIPTION
  链路：本地提交 → push 到 GitHub（备份/协作）→ git archive 打包 →
        scp 送到服务器 → 服务器解压 + 迁移 + 重启 + 健康检查。

  为什么不是服务器直接 git pull：这台服务器连不上 github.com
  （DNS 能解析，但 TCP 443 握手超时，属于网络层阻断）。所以传输走 scp，
  GitHub 只作为代码备份与协作源。

.EXAMPLE
  .\scripts\deploy.ps1                  # 提交 → push → 打包 → 部署

.EXAMPLE
  .\scripts\deploy.ps1 -SkipPush        # 本地已提交，只部署不 push

.EXAMPLE
  .\scripts\deploy.ps1 -Message "fix: xxx"
  # 有未提交改动时自动 commit（不 push 别的）

.NOTES
  服务器侧的接收脚本是仓库根目录的 deploy.sh。
#>
[CmdletBinding()]
param(
    [switch]$SkipPush,
    [string]$Message,
    [switch]$Force,
    [string]$Server = 'root@47.108.149.69',
    [string]$KeyPath = "$env:USERPROFILE\.ssh\eve-isk-deploy",
    [string]$Branch = 'main'
)

# 不能用 'Stop'：git / scp / ssh 都会往 stderr 写正常进度（"To https://..."、
# 传输统计），PS 5.1 在 Stop 模式下把它当致命错误，脚本会中途断掉。
# 改成 Continue，每个外部命令自己检查 $LASTEXITCODE。
$ErrorActionPreference = 'Continue'
$repoRoot = Split-Path -Parent $PSScriptRoot
Push-Location $repoRoot

$stamp = Get-Date -Format 'HH:mm:ss'
function Step($m) { Write-Host "[$stamp] [deploy] $m" -ForegroundColor Cyan }
function Warn($m) { Write-Host "[$stamp] [deploy] $m" -ForegroundColor Yellow }
function Fail($m) { Write-Host "[$stamp] [deploy] $m" -ForegroundColor Red }

try {
    # ---- 1. 工作区 ----
    $dirty = git status --porcelain
    if ($dirty) {
        if ($Message) {
            Step "有未提交改动，按 -Message 提交"
            git add -A
            # 用 -F 从临时文件读消息：多行 + 中文引号直接塞进 -m 会被 PowerShell
            # 拆成多个参数，git 把它们当成 pathspec（"error: pathspec 'state.characterId'
            # did not match any file(s)"），提交静默失败但脚本继续跑。
            $msgFile = Join-Path $env:TEMP 'jeve-commit-msg.txt'
            [System.IO.File]::WriteAllText(
                $msgFile, $Message, (New-Object System.Text.UTF8Encoding($false))
            )
            $commitOut = git -c user.name='jeve-web' -c user.email='dev@eve-toolsbot.com' commit -q -F $msgFile 2>&1
            Remove-Item $msgFile -ErrorAction SilentlyContinue
            if ($LASTEXITCODE -ne 0) {
                $commitOut | ForEach-Object { Write-Host "    $_" }
                Fail "提交失败"
                exit 1
            }
            Step "已提交：$($Message.Split("`n")[0])"
            $dirty = git status --porcelain
        }
        elseif (-not $Force) {
            Fail "工作区有未提交的改动，先 commit 再部署（或用 -Message / -Force）"
            $dirty | Select-Object -First 10 | ForEach-Object { Write-Host "    $_" }
            exit 1
        }
    }

    $sha = (git rev-parse --short HEAD).Trim()
    $subject = (git log -1 --format='%s').Trim()
    Step "本地版本 $sha  $subject"

    # ---- 2. 测试门：坏代码不该进 GitHub，更不该上生产 ----
    # 之前没有这道门，一次带着 2 个失败测试的提交照样推上去、照样部署了。
    if (-not $SkipTests) {
        $py = $null
        foreach ($cand in @($env:JEVE_PYTHON, (Join-Path $repoRoot ".venv\Scripts\python.exe"))) {
            if ($cand -and (Test-Path $cand)) { $py = $cand; break }
        }
        if (-not $py) {
            $cmd = Get-Command python -ErrorAction SilentlyContinue
            if ($cmd) { $py = $cmd.Source }
        }

        if (-not $py) {
            Warn "找不到 python 解释器，跳过单元测试（用 -PythonPath 指定，或 -SkipTests 显式跳过）"
        }
        else {
            Step "运行单元测试 ..."
            $env:PYTHONPATH = $repoRoot
            $env:PYTHONIOENCODING = 'UTF8'
            $testOut = & $py -m unittest discover -s tests -t . 2>&1
            $testCode = $LASTEXITCODE
            $testOut | Where-Object { $_ -match 'Ran \d+ tests|^OK|^FAILED|ERROR:|FAIL:' } |
                Select-Object -Last 6 | ForEach-Object { Write-Host "    $_" }
            if ($testCode -ne 0) {
                Fail "单元测试未通过，已中止（不会 push、不会部署）"
                exit 1
            }
            Step "单元测试通过"
        }

        $nodeCmd = Get-Command node -ErrorAction SilentlyContinue
        if ($nodeCmd) {
            Step "运行前端自检 ..."
            $feOut = & $nodeCmd.Source (Join-Path $repoRoot "scripts\check_frontend.js") 2>&1
            $feCode = $LASTEXITCODE
            $feOut | Where-Object { $_ -match '✗|X |自检通过|自检失败' } |
                Select-Object -Last 4 | ForEach-Object { Write-Host "    $_" }
            if ($feCode -ne 0) {
                Fail "前端自检未通过，已中止"
                exit 1
            }
            Step "前端自检通过"
        }
        else {
            Warn "找不到 node，跳过前端自检"
        }
    }
    else {
        Warn "跳过测试（-SkipTests）"
    }

    # ---- 3. push 到 GitHub ----
    if (-not $SkipPush) {
        Step "推送到 GitHub ..."
        $env:GIT_TERMINAL_PROMPT = '0'
        $env:GCM_INTERACTIVE = 'never'
        # 全局配了 127.0.0.1:7877 代理但不转发 HTTPS 隧道，用 -c 临时清空
        $out = git -c http.proxy= -c https.proxy= push origin $Branch 2>&1
        if ($LASTEXITCODE -ne 0) {
            $out | ForEach-Object { Write-Host "    $_" }
            Fail "push 失败"
            exit 1
        }
        $out | Where-Object { $_ -match 'main ->|Everything up-to-date' } | ForEach-Object { Write-Host "    $_" }
        Step "push 完成"
    }
    else {
        Step "跳过 push（-SkipPush）"
    }

    # ---- 4. 打包 ----
    $tarball = Join-Path $env:TEMP 'jeve-web.tar.gz'
    if (Test-Path $tarball) { Remove-Item $tarball -Force }
    git archive --format=tar.gz -o $tarball HEAD
    if ($LASTEXITCODE -ne 0) { Fail "git archive 失败"; exit 1 }
    $size = [math]::Round((Get-Item $tarball).Length / 1KB, 1)

    # 包里绝不能有 .env / data/
    $bad = git ls-tree -r --name-only HEAD | Where-Object { $_ -match '^\.env$|^data/' }
    if ($bad) { Fail "包里混进了敏感文件：$($bad -join ', ')"; exit 1 }

    Step "打包完成 $size KB（$sha）"

    # ---- 5. 上传 ----
    $sshOpts = @('-i', $KeyPath, '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=20')
    Step "上传到服务器 ..."
    $scpOut = & scp @sshOpts $tarball "$($Server):/tmp/jeve-web.tar.gz" 2>&1
    if ($LASTEXITCODE -ne 0) {
        $scpOut | ForEach-Object { Write-Host "    $_" }
        Fail "scp 失败"
        exit 1
    }
    Step "上传完成"

    # ---- 6. 服务器部署 ----
    Step "服务器执行 deploy.sh ..."
    $remote = "bash /srv/jeve-web/deploy.sh /tmp/jeve-web.tar.gz $sha"
    $sshOut = & ssh @sshOpts $Server $remote 2>&1
    $code = $LASTEXITCODE
    $sshOut | ForEach-Object { Write-Host "    $_" }

    if ($code -ne 0) {
        Fail "服务器部署失败（exit=$code）"
        Warn "回滚：ssh $Server 'cp -a /tmp/jeve-web.backup.*/ . && systemctl restart jeve-web'"
        exit 1
    }

    # ---- 7. 外网确认 ----
    Start-Sleep -Seconds 2
    try {
        $r = Invoke-WebRequest 'https://eve-toolsbot.com/healthz' -UseBasicParsing -TimeoutSec 10
        Step "外网检查 $($r.StatusCode)  $($r.Content)"
    }
    catch {
        Warn "外网检查失败（服务器本地已通过）：$($_.Exception.Message)"
    }

    Write-Host ''
    Step "部署完成：$sha  $subject"
}
finally {
    Pop-Location
}