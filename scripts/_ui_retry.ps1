# 每小时 UI 重试（agent-credit-ui-retry）：只重试 pending/deferred 的签到账户。
# 背景（2026-12-02 主人定调）：0:00 链路对让位/失败的账户，下一次机会要等到
# 次日 0:00——当天就漏了（Trae 12-02 pending 实证）。本任务每 60 分钟跑一次：
# 读 logs\checkin_last.json，挑出 pending/deferred 账户逐个 checkin --only；
# 键鼠空闲由 checkin 内部闸门把关（主人在用电脑时它自己会让位，绝不抢前台）。
# 已签账户在 checkin 里秒过，无开销。
# failed 不重试：反复失败=路线坏了（如 12-02 小浣熊「可用积分」入口找不到），
# 每小时弹客户端只会烦人——留给人工修路线。
# 退出码：0 正常结束（含无目标）。
param([switch]$Unattended, [switch]$ListOnly)

$ErrorActionPreference = "Continue"
# 计划任务里显式带 -Unattended：转成 checkin 认的环境变量，别再依赖「控制台窗口
# 可见不可见」的猜测（2026-10-29 00:34 那轮就误判过）。与 _daily_chain.ps1 同款。
if ($Unattended) { $env:AGENT_CREDIT_GATE_UNATTENDED = "1" }
$root = Split-Path -Parent $PSScriptRoot
$py = "$env:USERPROFILE\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if (-not (Test-Path $py)) { $py = (Get-Command python).Source }

$logPath = Join-Path $root "logs\_ui_retry.log"
function Log($m) {
    $s = (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " " + $m
    try { [System.IO.File]::AppendAllText($logPath, $s + "`n", (New-Object System.Text.UTF8Encoding($false))) } catch { }
    Write-Output $s
}

$last = Join-Path $root "logs\checkin_last.json"
if (-not (Test-Path $last)) { Log "no checkin_last.json, exit"; exit 0 }
$snap = $null
try { $snap = Get-Content -Raw -Encoding UTF8 $last | ConvertFrom-Json } catch { Log "snapshot unreadable, exit"; exit 0 }
if (-not $snap.date -or $snap.date -ne (Get-Date -Format "yyyy-MM-dd")) {
    Log ("snapshot is stale (" + $snap.date + "), exit")
    exit 0
}

$targets = @()
foreach ($p in $snap.accounts.PSObject.Properties) {
    $st = [string]$p.Value.status
    $isPending = ($st -eq "pending" -or $st -eq "deferred")
    $isDeferredFlag = ($p.Value.deferred -eq $true -or $p.Value.sync_deferred -eq $true)
    if ($isPending -or $isDeferredFlag) { $targets += $p.Name }
}
if ($targets.Count -eq 0) { Log "no pending/deferred targets, exit"; exit 0 }
Log ("retry targets: " + ($targets -join ","))

if ($ListOnly) { exit 0 }

foreach ($id in $targets) {
    Log ("retry " + $id + " …")
    & $py -u (Join-Path $root "credit.py") checkin --only $id | Out-Null
    Log ("retry " + $id + " done rc=" + $LASTEXITCODE)
}
exit 0
