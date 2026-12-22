# 每日任务 agent-credit-checkin 的唯一 action 入口。
# 为什么需要它：本机 Register-ScheduledTask -Xml 会静默丢掉第二个 <Exec>
# （与丢 TimeTrigger 同类怪癖，2026-10-19 实测），所以多个步骤包进一个脚本：
#   1. python credit.py checkin      —— 各家签到（Trae 走计划任务 OCR 链路）
#                                      末尾自动对账（WorkBuddy 逐条 / MonkeyCode 总量）并刷新积分看板
#                                      可见控制台先弹启动闸门：Y/Enter 立即开始，N/Esc 跳过今天的
#                                      UI 组，15s 无输入自动开始（无人值守不弹、不等空闲）
#   2. credit.py sync --only trae    —— checkin 领取成功时已顺带同步过明细；只有
#      trae_credit_sync.ps1           dump 不是今天的、且本轮不是 pending/failed 才补开 IDE 窗
#   3. python credit.py board        —— 所有 sync/补采跑完之后无条件重刷一次（收尾 sync
#                                      可能改余额；checkin 末尾那版是 sync 之前的）
# （2026-11-19 起 Qoder CN 退出自动签到：签到活动不再发积分，原步骤「sync --only
#  qodercn / ui_claim_qodercn.ps1 -Usage / 到账自检」一并移除，详见 catalog qodercn notes）
# 补不补由 logs/checkin_last.json 决定（checkin 每轮都会写本轮各账户状态）。
#
# -Unattended：计划任务的 action 显式传入时直接按无人值守处理；
# 老任务/手动触发没有这个开关时，再看父进程是不是 Task Scheduler（svchost）。
# 不靠「控制台窗口是否可见」猜：任务里的可见性判定不可靠，2026-10-29 00:34
# 那轮就被误判成可见，白等 15 秒。
param([switch]$Unattended)

$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
$chainStart = Get-Date

# 阶段心跳：计划任务只显示 Running，看不出是在等键鼠空闲还是真在干活。
# credit.py status 会读这份文件，把「等待中 / 执行中」区分开（15 分钟内的才认）。
function Set-ChainPhase([string]$phase, [string]$note) {
    $at = Get-Date
    try {
        $path = Join-Path $root "logs\chain_state.json"
        @{
            date  = $at.ToString("yyyy-MM-dd")
            at    = $at.ToString("yyyy-MM-dd HH:mm:ss")
            pid   = $PID
            phase = $phase
            note  = $note
        } | ConvertTo-Json -Compress | Set-Content -Path $path -Encoding UTF8
    } catch { }
    # 每日档案 · 3-运行流程：阶段心跳另逐行追加一份，事后能复盘「当时走到哪一步」。
    try {
        $flowDir = Join-Path $root ("logs\daily\" + $at.ToString("yyyy-MM-dd") + "\3-运行流程")
        New-Item -ItemType Directory -Force -Path $flowDir | Out-Null
        [System.IO.File]::AppendAllText((Join-Path $flowDir "chain.log"),
            ($at.ToString("yyyy-MM-dd HH:mm:ss") + " [" + $phase + "] " + $note + "`n"),
            (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
}

$isTaskHost = $false
$parentName = ""
try {
    $self = Get-CimInstance Win32_Process -Filter "ProcessId=$PID" -ErrorAction Stop
    if ($self -and $self.ParentProcessId) {
        $parent = Get-CimInstance Win32_Process -Filter ("ProcessId=" + $self.ParentProcessId) -ErrorAction SilentlyContinue
        if ($parent) {
            $parentName = [string]$parent.Name
            if ($parentName -match '^(svchost|taskhostw|taskeng)\.exe$') { $isTaskHost = $true }
        }
    }
} catch { }
$unattended = ($Unattended -or $isTaskHost)
if ($unattended) { $env:AGENT_CREDIT_GATE_UNATTENDED = "1" }
try {
    Add-Content -Path (Join-Path $root "logs\_chain_env.txt") -Encoding UTF8 -Value (
        (Get-Date -Format "yyyy-MM-dd HH:mm:ss") + " pid=$PID parent='$parentName' " +
        "flag=$Unattended taskhost=$isTaskHost unattended=$unattended " +
        "cmd=[" + [Environment]::CommandLine + "]")
} catch { }

$py = "$env:USERPROFILE\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if (-not (Test-Path $py)) { $py = (Get-Command python).Source }

# ---- 签到计划（checkin-plan.yaml）：每次链路启动现读 --------------------------
# 决定「今天签谁」。checkin 内部会按它跳过停用/时间窗外的账户；这里额外挡掉
# checkin 之外的步骤（ac2 自动领取、AutoClaw 明细采集、Trae 补采），保证停用日
# 不会有任何路径拉起客户端。解析只在 Python 一处（credit.py checkin --list），
# PowerShell 只读结论，不再写第二套 YAML 解析器/临时开关。
$planState = @{}
try {
    $planRaw = & $py -u "$root\credit.py" checkin --list --json 2>$null
    $plan = ($planRaw -join "`n") | ConvertFrom-Json
    foreach ($a in @($plan.accounts)) { $planState[[string]$a.id] = [string]$a.state }
} catch {
    Write-Host ("签到计划读取失败（" + $_.Exception.Message + "），按全量执行")
}
function Test-PlanBlocked([string]$id) {
    if ($planState.ContainsKey($id)) { return ($planState[$id] -ne "enabled") }
    return $false
}

# ---- 防撞锁 ----------------------------------------------------------------
# 2026-10-29 的漏签：前一条链路 23:58 启动、跨过零点跑到 00:03，计划任务
# IgnoreNew 把 00:00:45 的触发直接丢了。现在计划任务改 Queue（见
# register-daily-task.ps1），这里再用一把锁兜住手动/重叠触发：
# 整条链持有 logs\checkin.lock（FileShare.None），Python 端 credit checkin 抢同一把。
# 进程被结束/崩溃时句柄自动释放，不会有需要人工删的残留锁。
$lockPath = Join-Path $root "logs\checkin.lock"
New-Item -ItemType Directory -Force -Path (Split-Path $lockPath) | Out-Null
$lockStream = $null
$lockDeadline = (Get-Date).AddMinutes(20)
$lockWaitLogged = $false
while ($null -eq $lockStream) {
    try {
        $lockStream = [System.IO.File]::Open(
            $lockPath,
            [System.IO.FileMode]::OpenOrCreate,
            [System.IO.FileAccess]::ReadWrite,
            [System.IO.FileShare]::None)
    } catch {
        if ((Get-Date) -ge $lockDeadline) {
            Write-Host "另一个签到链路已持有 logs\checkin.lock 超过 20 分钟，本次放弃（下次触发照常）"
            exit 0
        }
        if (-not $lockWaitLogged) {
            Write-Host "另一个签到链路正在运行，等它结束后自动继续（最多 20 分钟）…"
            $lockWaitLogged = $true
        }
        Start-Sleep -Seconds 5
    }
}
# 子进程（credit checkin）看到这个变量就不再抢锁，否则会自己把自己锁在门外。
$env:AGENT_CREDIT_LOCK_HELD = "1"

# 定向重跑（诊断用）：logs\chain_only.txt 存在时只跑文件里列出的账户，不跑全量。
# 计划任务的 action 参数是固定的（本机没法给已注册任务追加参数），要以最高权限
# 单独复测某几家时，把账户 id 逐行写进这个文件再触发任务即可；跑完删掉文件恢复。
# 特殊值 ac2 = AutoClaw2 自动领取脚本（它不在 credit checkin 的账户表里）。
$onlyFile = Join-Path $root "logs\chain_only.txt"
$scopedIds = @()
if (Test-Path $onlyFile) {
    try {
        $scopedIds = @(Get-Content -Encoding UTF8 $onlyFile |
            ForEach-Object { $_.Trim() } |
            Where-Object { $_ -and -not $_.StartsWith("#") })
    } catch { $scopedIds = @() }
}
if ($scopedIds.Count -gt 0) {
    Set-ChainPhase "scoped" ("定向重跑：" + ($scopedIds -join ","))
} else {
    Set-ChainPhase "checkin" "全量签到开始（UI 组可能先等键鼠空闲）"
}

try {
    if ($scopedIds.Count -gt 0) {
        foreach ($id in $scopedIds) {
            if ($id -eq "ac2") {
                if (Test-PlanBlocked "autoclaw2") { Write-Host "AutoClaw 2.0 今日停用（checkin-plan.yaml autoclaw2），跳过 ac2"; continue }
            } elseif (Test-PlanBlocked $id) {
                Write-Host ($id + " 今日停用/时间窗外（checkin-plan.yaml），跳过")
                continue
            }
            Write-Host ("定向重跑 " + $id + " …")
            if ($id -eq "ac2") {
                & $py -u "$root\scripts\ac2_autocheckin.py"
            } else {
                & $py -u "$root\credit.py" checkin --only $id
            }
            Write-Host ("定向重跑 " + $id + " rc=" + $LASTEXITCODE)
        }
        return
    }

    & $py -u "$root\credit.py" checkin

    # 启动闸门（agent_credit/gate.py）：主人按 N/Esc 就跳过今天会弹窗的后续步骤，
    # 别签到都拒了还去开 IDE 窗口 / 搬 Qoder。date + at 都要对得上（60 分钟内），
    # 防止 checkin 没跑到闸门时读到昨天/今早的旧结论。
    $skipUi = $false
    $gateFile = Join-Path $root "logs\gate_last.json"
    if (Test-Path $gateFile) {
        try {
            $gate = Get-Content -Raw -Encoding UTF8 $gateFile | ConvertFrom-Json
            $gateAt = [datetime]::ParseExact($gate.at, "yyyy-MM-dd HH:mm:ss", $null)
            $fresh = ((Get-Date) - $gateAt).TotalMinutes -lt 60
            if ($gate.action -eq "skip_ui" -and
                $gate.date -eq (Get-Date -Format "yyyy-MM-dd") -and $fresh) {
                $skipUi = $true
            }
        } catch { }
    }
    if ($skipUi) {
        Write-Host "启动闸门：主人按 N 跳过了今天的 UI 签到，跳过 Trae 明细同步。"
        exit 0
    }

    # 2026-10-30：读 checkin 本轮结果快照。pending/failed 说明领取没成，1 分钟后再开
    # 一次 UI/IDE 拉明细没有任何收益——10-30 00:06 那轮 Qoder 刚报 notfound，这里又跑
    # 一遍 -Usage 白等 90s。skipped（今日已签）与 ok 都允许补拉：已签日也可能只是
    # 台账里的用量记录过期，补点一次能自愈。没有记录（--only 单账户跑）按允许处理。
    $resFile = Join-Path $root "logs\checkin_last.json"
    $statusOf = @{}
    if (Test-Path $resFile) {
        try {
            $snap = Get-Content -Raw -Encoding UTF8 $resFile | ConvertFrom-Json
            if ($snap.accounts) {
                foreach ($p in $snap.accounts.PSObject.Properties) {
                    $statusOf[$p.Name] = [string]$p.Value.status
                }
            }
        } catch { }
    }

    # 主人在用电脑时 checkin 会把 UI 组整组让位（快照里 deferred=true）。
    # 这里最多补两轮：先等键鼠连续空闲，再按账户续跑；主人一直在用就留给下一次
    # 触发（00:00 / 登录 +5min 各一次），绝不硬抢前台。总时长受 $resumeDeadline 约束，
    # 不会顶穿计划任务的 30 分钟 ExecutionTimeLimit。
    $deferredIds = New-Object System.Collections.ArrayList
    try {
        $snap0 = Get-Content -Raw -Encoding UTF8 $resFile | ConvertFrom-Json
        if ($snap0.accounts) {
            foreach ($p in $snap0.accounts.PSObject.Properties) {
                # deferred=UI 组让位；sync_deferred=领取正常但客户端正在使用、对账跳过
                if ($p.Value.deferred -eq $true -or $p.Value.sync_deferred -eq $true) {
                    [void]$deferredIds.Add($p.Name)
                }
            }
        }
    } catch { }
    if ($deferredIds.Count -gt 0) {
        Write-Host ("本轮让位：" + ($deferredIds -join ",") + "；等空闲后自动续跑")
        # 整条链最多 22 分钟（计划任务上限 30 分钟，留给最后几次客户端启动）。
        $resumeDeadline = $chainStart.AddMinutes(22)
        # 外层已经确认过一次连续空闲；续跑的账户级闸门只再等 90s，
        # 避免 5 家 × 300s 把一轮拖过 22 分钟上限（2026-11-11 复盘）。
        $prevIdleWait = $env:AGENT_CREDIT_UI_IDLE_WAIT
        $env:AGENT_CREDIT_UI_IDLE_WAIT = "90"
        try {
            for ($round = 1; $round -le 2 -and $deferredIds.Count -gt 0; $round++) {
                if ((Get-Date) -ge $resumeDeadline) { break }
                $idleUntil = (Get-Date).AddSeconds(300).ToString("HH:mm:ss")
                Set-ChainPhase "waiting_idle" ("等键鼠连续空闲 60s（最晚 " + $idleUntil + "）")
                & $py -u "$root\credit.py" idle --threshold 60 --max 300 | Out-Null
                if ($LASTEXITCODE -ne 0) {
                    Write-Host "主人仍在操作，UI 签到留到下一次触发（或手动 credit checkin）"
                    break
                }
                $still = New-Object System.Collections.ArrayList
                $ids = @($deferredIds)
                for ($i = 0; $i -lt $ids.Count; $i++) {
                    if ((Get-Date) -ge $resumeDeadline) {
                        for ($j = $i; $j -lt $ids.Count; $j++) { [void]$still.Add($ids[$j]) }
                        break
                    }
                    $id = $ids[$i]
                    if (Test-PlanBlocked $id) { Write-Host ($id + " 今日停用/时间窗外（checkin-plan.yaml），续跑跳过"); continue }
                    Write-Host ("续跑 " + $id + " …")
                    Set-ChainPhase "resume" ("续跑 " + $id)
                    & $py -u "$root\credit.py" checkin --only $id
                    $one = $null
                    $isDeferred = $false
                    try {
                        $one = (Get-Content -Raw -Encoding UTF8 $resFile | ConvertFrom-Json).accounts.$id
                        if ($one -and ($one.deferred -eq $true -or $one.sync_deferred -eq $true)) {
                            $isDeferred = $true
                        }
                    } catch { }
                    if ($isDeferred) {
                        [void]$still.Add($id)
                        if ($one -and $one.deferred -eq $true) {
                            # 主人回来了：后面每个账户都会再等满一次闸门，没意义。
                            # 剩余账户原样留给下一次触发，不再逐个空等。
                            for ($j = $i + 1; $j -lt $ids.Count; $j++) { [void]$still.Add($ids[$j]) }
                            break
                        }
                    }
                }
                $deferredIds = $still
                if ($deferredIds.Count -gt 0) { Start-Sleep -Seconds 120 }
            }
        } finally {
            if ($null -eq $prevIdleWait) {
                Remove-Item Env:\AGENT_CREDIT_UI_IDLE_WAIT -ErrorAction SilentlyContinue
            } else {
                $env:AGENT_CREDIT_UI_IDLE_WAIT = $prevIdleWait
            }
        }
        if ($deferredIds.Count -eq 0) { Write-Host "UI 组续跑完成" }
        else { Write-Host ("仍让位：" + ($deferredIds -join ",") + "（下一轮触发再试）") }
    }

    Set-ChainPhase "sync" "对账与补采（Trae / AutoClaw）"
    # Trae：checkin 里「领取 + 明细同步」已经合并做过（领取成功后趁客户端还开着开
    # IDE 窗、等扩展 dump、登记），这里先对账；只有 dump 不是今天的才补开一次 IDE 窗。
    if (Test-PlanBlocked "trae") {
        Write-Host "Trae 今日停用/时间窗外（checkin-plan.yaml）：跳过明细同步与补采"
    } else {
        & $py -u "$root\credit.py" sync --only trae
        if ($LASTEXITCODE -ne 0) {
            # 2026-12-12：sync 失败通常是 dump 还是昨天的。即便本轮签到 pending/failed，
            # 余额也会因为当天用量变化而漂移；不补拉就会让台账/看板一直停在旧值。
            # 所以不再按领取结果跳过，统一补开一次 IDE 窗拿新鲜 dump 再对账。
            $traeStatus = if ($statusOf.ContainsKey('trae')) { [string]$statusOf['trae'] } else { 'unknown' }
            Write-Host ("Trae 明细同步失败（本轮 " + $traeStatus + "），补开 IDE 窗拉新鲜 dump 校准余额")
            & powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$root\scripts\trae_credit_sync.ps1"
            & $py -u "$root\credit.py" sync --only trae
        }
    }

    # 看板移到链路末尾（所有 sync/补采之后）统一刷新，见下方 Set-ChainPhase "board"。

    # AutoClaw2（2.0）第二套签到（2026-12-01 新增）：asset-operation 签到在渲染层
    # 启动时自动领取（实验组 C=on_login，autoPopupDate 在 claim settle 后写），
    # 主人当天没开 2.0 就会漏领（11-30 断签实证）。这里冷启动等领取落袋再关掉
    # 自己拉起的实例；2.0 已在跑或主人正在用电脑就让位。只杀自己的 PID 树。
    # 2026-12-19：以前整条链只调一次，一碰上键鼠门禁（idle<8s）就 deferred_busy
    # 结束，当天再也没有补跑——12-18 的路径解析修复也因此从未真正执行过。脚本
    # 内部现在会先等空闲；这里再做同一天内的有限次延迟重试（最多 3 次、间隔 120s）。
    if (Test-PlanBlocked "autoclaw2") {
        Write-Host "AutoClaw 2.0 今日停用（checkin-plan.yaml autoclaw2）：跳过 2.0 自动领取（ac2）"
    } else {
        Set-ChainPhase "ac2_checkin" "AutoClaw2 自动签到（冷启动等领取）"
        $ac2Day = (Get-Date).Date
        for ($ac2Try = 1; $ac2Try -le 3; $ac2Try++) {
            & $py -u "$root\scripts\ac2_autocheckin.py"
            $ac2Rc = $LASTEXITCODE
            Write-Host ("AutoClaw2 自动签到 rc=" + $ac2Rc + "（第 " + $ac2Try + "/3 次）")
            if ($ac2Rc -ne 3) { break }
            if ((Get-Date).Date -ne $ac2Day) { Write-Host "已跨天，不再重试 AutoClaw2"; break }
            if ($ac2Try -lt 3) {
                Set-ChainPhase "ac2_retry" ("AutoClaw2 让位，120s 后第 " + ($ac2Try + 1) + " 次重试")
                Start-Sleep -Seconds 120
            }
        }
    }

    # AutoClaw 积分明细（2026-11-10 新增）：checkin 已把客户端杀掉，这里冷启动
    # 采集积分明细页（只读 UI 路线，只点余额数字/获得/加载更多/返回），再对账
    # 登记逐条到期时间。checkin 末尾的自动对账会因为没有当天采集先报一次失败——
    # 预期行为，不影响退出码；这一步才是真正的登记。
    if (Test-PlanBlocked "autoclaw2") {
        Write-Host "AutoClaw 2.0 今日停用（checkin-plan.yaml autoclaw2）：跳过积分明细采集（不拉起客户端）"
    } else {
        & $py -u "$root\scripts\autoclaw_credits_ui_capture2.py"
        if ($LASTEXITCODE -eq 0) {
            & $py -u "$root\credit.py" sync --only autoclaw
        } else {
            Write-Host ("AutoClaw 积分明细采集失败（rc=" + $LASTEXITCODE + "），本轮不登记")
        }
    }

    # 看板必须放在所有 sync/补采之后：checkin 末尾刷的那一版是「收尾 sync」之前的。
    # 12-19 00:09:04 看板生成之后，sync --only trae 才把 Trae 从 3,668 校正到 2,945，
    # 看板没再刷、合计虚高 723。sync 成功也可能改余额（不止补拉失败那条路），
    # 所以不再按「补拉跑没跑过」判断，无条件重生成一次。
    Set-ChainPhase "board" "收尾刷新积分看板"
    & $py -u "$root\credit.py" board
} finally {
    Set-ChainPhase "done" ("本轮链路结束，耗时 " + [int]((Get-Date) - $chainStart).TotalSeconds + "s")
    if ($lockStream) {
        $lockStream.Close()
        $lockStream = $null
    }
}
