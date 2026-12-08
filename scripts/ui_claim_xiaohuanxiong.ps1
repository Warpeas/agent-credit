# Xiaohuanxiong desktop check-in verification (no sign-in button exists).
# Opening the signed-in client grants the daily credits. Success requires the
# client's own points details to show today's grant and its extended expiry.
param(
    [Parameter(Mandatory = $true)][string]$ProcessMatch,
    [string]$OutFile = "",
    [string]$Today = "",
    [int]$ExpectedAmount = 300,
    [int]$WaitSeconds = 45
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class XiaoHuanNative {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern void mouse_event(int dwFlags, int dx, int dy, int dwButtons, int dwExtraInfo);
}
"@

$script:healed = $false
$script:restartedProcId = -1   # 自愈重启拉起的进程 PID；-1=未自愈（客户端是主人开的，不清理）

function Close-OwnInstance {
    # 恢复到「签到前」的运行状态（2026-12-04 引入、2026-12-05 修复两个 bug）。
    # 仅当客户端是本脚本自愈重启拉起的（$script:restartedProcId>=0）才清理；
    # 主人本来就开着的实例（为 -1）绝不清理，避免误杀正在使用的客户端。
    #
    # bug1（12-05 实测残留 5 个孤儿进程）：脚本 Start-Process 拉起的 launcher 启动
    #   主窗口进程后就退出了（主窗口进程的父进程已死），主窗口与 crashpad/gpu/network/
    #   renderer 是「同根的兄弟」，不是父子。taskkill /T 沿父子链杀，杀不到这些兄弟——
    #   所以签完后整组留下。现在改为：先算出签到组的孤儿根，再对根整树 kill。
    # bug2：原实现「遍历所有同名进程逐个 kill」会误杀宿主 Box-Agent 的小浣熊 MCP 服务
    #   （命令行含 mcp.cjs、父进程 box-agent-acp.exe，是常驻正常服务）。现在排除它。
    if ($script:restartedProcId -lt 0) { return }

    # 收集签到组候选：同名进程里，排除宿主 MCP 服务（--headless / mcp.cjs）。
    $group = New-Object System.Collections.ArrayList
    foreach ($p in (Get-CimInstance Win32_Process -Filter "Name='商汤小浣熊.exe'" -ErrorAction SilentlyContinue)) {
        $cmd = [string]$p.CommandLine
        if ($cmd -match 'mcp\.cjs|browser-tools|--headless') { continue }  # 宿主 MCP 服务，别碰
        [void]$group.Add([int]$p.ProcessId)
    }
    if ($group.Count -eq 0) { return }
    $groupIds = @($group)

    # 由记录的主窗口 PID 追到「孤儿根」：父进程不在同名进程集合里（已退出或非本组）即为根。
    $rootId = $script:restartedProcId
    $byId = @{}
    foreach ($pid in $groupIds) { $byId[$pid] = $true }
    for ($i = 0; $i -lt 8; $i++) {
        $me = Get-CimInstance Win32_Process -Filter "ProcessId=$rootId" -ErrorAction SilentlyContinue
        if (-not $me) { break }
        $ppid = [int]$me.ParentProcessId
        if (-not $byId.ContainsKey($ppid)) { break }   # 父已不在本组 → 我就是根
        $rootId = $ppid
    }
    try {
        # 先整树 kill 孤儿根（覆盖主窗口 + 它已派生的子进程），
        # 再对组内剩余的兄弟进程逐个 kill（crashpad/gpu/network 等同根孤儿）。
        Start-Process -FilePath "taskkill.exe" -ArgumentList "/PID", $rootId, "/T", "/F" `
            -WindowStyle Hidden -ErrorAction SilentlyContinue
        foreach ($pid in $groupIds) {
            if ($pid -eq $rootId) { continue }
            Start-Process -FilePath "taskkill.exe" -ArgumentList "/PID", $pid, "/T", "/F" `
                -WindowStyle Hidden -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 800
    } catch { }
}
function Save-Result([string]$status, [string]$detail) {
    $payload = @{ status = $status; detail = $detail } | ConvertTo-Json -Compress
    if ($OutFile) {
        [System.IO.File]::WriteAllText($OutFile, $payload, (New-Object System.Text.UTF8Encoding($false)))
    }
    # 无论签到结果如何，都恢复到「签到前」状态（清掉本脚本自己重启拉起的进程）。
    Close-OwnInstance
    Write-Output $payload
    if ($status -eq "ok") { exit 0 }
    exit 2
}

if (-not $Today) { $Today = (Get-Date).ToString("yyyy-MM-dd") }
$grantDay = [datetime]::ParseExact($Today, "yyyy-MM-dd", $null)
$expectedExpiry = $grantDay.AddDays(6).ToString("MM-dd")
$patterns = @($ProcessMatch.Split("|") | Where-Object { $_ })

$proc = $null
$deadline = (Get-Date).AddSeconds($WaitSeconds)
while ((Get-Date) -lt $deadline) {
    $proc = Get-Process | Where-Object {
        $candidate = $_
        if ($candidate.MainWindowHandle -eq [IntPtr]::Zero) { return $false }
        foreach ($pattern in $patterns) {
            if ($candidate.ProcessName -like "*$pattern*") { return $true }
        }
        return $false
    } | Select-Object -First 1
    if ($proc) { break }
    Start-Sleep -Milliseconds 800
}
if (-not $proc) { Save-Result "notfound" "未找到小浣熊客户端主窗口" }

[void][XiaoHuanNative]::ShowWindow($proc.MainWindowHandle, 9)
Start-Sleep -Milliseconds 400
[void][XiaoHuanNative]::SetForegroundWindow($proc.MainWindowHandle)
Start-Sleep -Milliseconds 500
$root = [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
if (-not $root) { Save-Result "failed" "无法附加 UI Automation" }

$types = @(
    [System.Windows.Automation.ControlType]::Button,
    [System.Windows.Automation.ControlType]::Hyperlink,
    [System.Windows.Automation.ControlType]::Text,
    [System.Windows.Automation.ControlType]::Custom,
    [System.Windows.Automation.ControlType]::Pane
)
function Get-Names($rootEl) {
    $names = New-Object System.Collections.Generic.List[string]
    foreach ($type in $types) {
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $type)
        try { $els = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond) }
        catch { continue }
        for ($i = 0; $i -lt $els.Count; $i++) {
            $name = $els.Item($i).Current.Name
            if (-not [string]::IsNullOrWhiteSpace($name)) { $names.Add($name.Trim()) }
        }
    }
    return $names
}
function Invoke-Element($el) {
    try {
        $pat = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $pat.Invoke()
        return $true
    } catch {}
    try {
        $point = $el.GetClickablePoint()
        [void][XiaoHuanNative]::SetForegroundWindow($proc.MainWindowHandle)
        Start-Sleep -Milliseconds 100
        [System.Windows.Forms.Cursor]::Position = New-Object System.Drawing.Point([int]$point.X, [int]$point.Y)
        Start-Sleep -Milliseconds 100
        [XiaoHuanNative]::mouse_event(0x0002, 0, 0, 0, 0)
        [XiaoHuanNative]::mouse_event(0x0004, 0, 0, 0, 0)
        return $true
    } catch { return $false }
}
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

function Open-Details([System.Windows.Automation.AutomationElement]$rootEl) {
    $names = @(Get-Names $rootEl)
    # 详情可能已开着（用户刚看过或上一轮成功）；此时只读，不再次点击入口。
    if ((($names -join "`n") -match "积分构成") -and (($names -join "`n") -match "积分明细")) { return $true }
    foreach ($type in $types) {
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $type)
        try { $els = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond) }
        catch { continue }
        for ($i = 0; $i -lt $els.Count; $i++) {
            $el = $els.Item($i)
            if ($el.Current.Name.Trim() -match "^可用积分(?::|\s)*\d+$" -and $el.Current.IsEnabled) {
                if (Invoke-Element $el) { return $true }
            }
        }
    }
    return $false
}
function Restart-WithA11y {
    # 自愈（2026-12-02）：新版渲染层默认不建无障碍树（UIA 只剩外壳 Pane，
    # 「可用积分」入口消失）。带参数重启客户端让 UIA 树回来，返回新主窗口进程。
    $script:healed = $true
    $exes = @(Get-Process -Name "商汤小浣熊" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Path -First 1)
    Get-Process -Name "商汤小浣熊" -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    $exe = if ($exes.Count -gt 0 -and $exes[0]) { $exes[0] } else { "C:\Program Files\raccoon-ai\商汤小浣熊.exe" }
    Start-Process -FilePath $exe -ArgumentList "--force-renderer-accessibility"
    $deadline2 = (Get-Date).AddSeconds(40)
    while ((Get-Date) -lt $deadline2) {
        $p2 = Get-Process -Name "商汤小浣熊" -ErrorAction SilentlyContinue |
            Where-Object { $_.MainWindowHandle -ne [IntPtr]::Zero } | Select-Object -First 1
        if ($p2) {
            $script:restartedProcId = $p2.Id
            return $p2
        }
        Start-Sleep -Milliseconds 800
    }
    return $null
}

$opened = Open-Details $root
if (-not $opened) {
    $p2 = Restart-WithA11y
    if ($p2) {
        [void][XiaoHuanNative]::ShowWindow($p2.MainWindowHandle, 9)
        Start-Sleep -Milliseconds 1200
        [void][XiaoHuanNative]::SetForegroundWindow($p2.MainWindowHandle)
        Start-Sleep -Milliseconds 500
        $root = [System.Windows.Automation.AutomationElement]::FromHandle($p2.MainWindowHandle)
        $proc = $p2
        $opened = Open-Details $root
    }
}
if (-not $opened) { Save-Result "failed" "未找到可点击的「可用积分」详情入口（含 a11y 自愈重启）" }

$body = ""
$names = @()
$detailDeadline = (Get-Date).AddSeconds(20)
# 抓取详情文本（2026-12-04 增强）：之前只从主窗口句柄 $root 重复抓，Electron 的积分详情
# 常是独立的顶层弹窗，主窗口 UIA 树看不到它——这正是「详情已打开但页面为空」的原因。
# 现在遍历进程的全部顶层窗口（含弹窗）逐一抓取，任一窗口命中即采用。
function Get-Names-AllWindows {
    $agg = New-Object System.Collections.Generic.List[string]
    $pidToUse = $proc.Id
    $wins = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
        [System.Windows.Automation.TreeScope]::Children,
        (New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $pidToUse)))
    for ($i = 0; $i -lt $wins.Count; $i++) {
        try {
            foreach ($n in @(Get-Names $wins.Item($i))) { $agg.Add($n) }
        } catch { }
    }
    # 兜底：再抓一次主窗口（详情若是主窗口内的视图则由这里命中）
    foreach ($n in @(Get-Names $root)) { $agg.Add($n) }
    return $agg
}
while ((Get-Date) -lt $detailDeadline) {
    Start-Sleep -Seconds 1
    $names = @(Get-Names-AllWindows)
    $body = $names -join "`n"
    if ($body -match "积分构成" -and $body -match "积分明细") { break }
}
if ($body -notmatch "积分构成" -or $body -notmatch "积分明细") {
    Save-Result "failed" "已点击积分入口，但积分详情未打开（可能页面改版）"
}

$extensionRule = $body -match "每日积分每天\s+00:00\s+发放[^\n]*有效期延长至\s+7\s*天"
$entryPattern = "每日积分发放\s*\n" + [regex]::Escape($Today) +
    "\s+00:00\s*·\s*有效期至\s+" + [regex]::Escape($expectedExpiry) +
    "\s+24:00\s*\n\+" + [regex]::Escape([string]$ExpectedAmount) + '(?:\s|$)'
$entry = [regex]::Match($body, $entryPattern)
if (-not $entry.Success) {
    $nearby = @($names | Where-Object {
        $_ -match "每日积分发放|$([regex]::Escape($Today))|有效期至|^\+"
    } | Select-Object -Last 12) -join " | "
    Save-Result "pending" ("积分详情已打开，但未确认今日 +$ExpectedAmount 且有效期至 $expectedExpiry 24:00；页面: " + $nearby)
}
if (-not $extensionRule) {
    Save-Result "pending" ("已确认今日 +$ExpectedAmount、有效期至 $expectedExpiry 24:00，但未确认登录延长 7 天的规则文案")
}
$healNote = if ($script:healed) { "；经 a11y 自愈重启" } else { "" }
Save-Result "ok" ("客户端积分详情确认：$Today 00:00 发放 +$ExpectedAmount，有效期至 $expectedExpiry 24:00；登录延长 7 天规则仍在 [granted] $ExpectedAmount$healNote")
