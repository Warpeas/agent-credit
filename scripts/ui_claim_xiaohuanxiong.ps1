# Xiaohuanxiong desktop claim (2026-12-11 新机制适配 + 拆雷版).
#
# 旧机制：打开已登录客户端即发放当日积分，无签到按钮 —— 只需核对积分明细里
#   今日 +300 发放条目与 7 天有效期。
# 新机制（2026-12-11 实测）：客户端出现「领取积分」按钮（今日积分待领取，
#   24:00 前领取、领取后可用 7 天）；点击后会弹出滑块安全验证。
#   本脚本只负责「点一下领取」，把滑块交还人工，绝不模拟/绕过验证（SAFETY 红线）。
#   2026-12-18 起出滑块时返回 status=manual（需要人工处理），不再混进 pending/failed：
#   汇总里单列 manual，提示语直接写清「拖完滑块后 record 入账」。
#
# 安全（2026-12-11 拆雷）：本脚本一律不 Stop-Process / taskkill / Start-Process
#   客户端。旧版有 Restart-WithA11y（强杀同名进程再带 --force-renderer-accessibility
#   重启），会误杀宿主 Box-Agent 依赖的小浣熊常驻 MCP 服务、把正在运行的助手一起
#   带下线，已整体移除；关闭「本次新拉起实例」的收尾统一交给 Python 侧按 PID 差集做。
#   a11y 树不可用/找不到控件时改为安全放弃（pending）并给出人工提示。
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
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class XiaoHuanNative {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern void mouse_event(int dwFlags, int dx, int dy, int dwButtons, int dwExtraInfo);
}
"@

function Save-Result([string]$status, [string]$detail) {
    $payload = @{ status = $status; detail = $detail } | ConvertTo-Json -Compress
    if ($OutFile) {
        [System.IO.File]::WriteAllText($OutFile, $payload, (New-Object System.Text.UTF8Encoding($false)))
    }
    Write-Output $payload
    if ($status -eq "ok" -or $status -eq "already") { exit 0 }
    exit 2
}

if (-not $Today) { $Today = (Get-Date).ToString("yyyy-MM-dd") }
$grantDay = [datetime]::ParseExact($Today, "yyyy-MM-dd", $null)
$expectedExpiry = $grantDay.AddDays(6).ToString("MM-dd")
$patterns = @($ProcessMatch.Split("|") | Where-Object { $_ })

# 1) 附加到已运行的主窗口（绝不启动、绝不重启客户端）
$proc = $null
$deadline = (Get-Date).AddSeconds($WaitSeconds)
while ((Get-Date) -lt $deadline) {
    $proc = Get-Process | Where-Object {
        $c = $_
        if ($c.MainWindowHandle -eq [IntPtr]::Zero) { return $false }
        foreach ($p in $patterns) { if ($c.ProcessName -like "*$p*") { return $true } }
        return $false
    } | Select-Object -First 1
    if ($proc) { break }
    Start-Sleep -Milliseconds 800
}
if (-not $proc) { Save-Result "notfound" "未找到小浣熊客户端主窗口（本脚本不自动启动/重启，请手动打开客户端后重试）" }

[void][XiaoHuanNative]::ShowWindow($proc.MainWindowHandle, 9)
Start-Sleep -Milliseconds 400
[void][XiaoHuanNative]::SetForegroundWindow($proc.MainWindowHandle)
Start-Sleep -Milliseconds 500
$root = [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
if (-not $root) { Save-Result "failed" "无法附加 UI Automation（不重启客户端，请手动打开积分页后重试）" }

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
# Electron 的积分页/领取弹窗常是独立顶层窗口，主窗口 UIA 树看不到 —— 遍历进程全部
# 顶层窗口逐一抓取，任一命中即采用（沿用 2026-12-04 增强）。
function Get-Names-AllWindows {
    $agg = New-Object System.Collections.Generic.List[string]
    $pidToUse = $proc.Id
    $wins = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
        [System.Windows.Automation.TreeScope]::Children,
        (New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $pidToUse)))
    for ($i = 0; $i -lt $wins.Count; $i++) {
        try { foreach ($n in @(Get-Names $wins.Item($i))) { $agg.Add($n) } } catch { }
    }
    foreach ($n in @(Get-Names $root)) { $agg.Add($n) }
    return $agg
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
# 在进程全部顶层窗口里按名字正则找一个控件（可要求 IsEnabled）。
function Find-ElementByName([string]$namePattern, [bool]$needEnabled) {
    $wins = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
        [System.Windows.Automation.TreeScope]::Children,
        (New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)))
    $roots = New-Object System.Collections.Generic.List[object]
    for ($i = 0; $i -lt $wins.Count; $i++) { [void]$roots.Add($wins.Item($i)) }
    [void]$roots.Add($root)
    foreach ($w in $roots) {
        foreach ($type in $types) {
            $cond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $type)
            try { $els = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond) }
            catch { continue }
            for ($i = 0; $i -lt $els.Count; $i++) {
                $el = $els.Item($i)
                if ($el.Current.Name.Trim() -match $namePattern) {
                    if (-not $needEnabled -or $el.Current.IsEnabled) { return $el }
                }
            }
        }
    }
    return $null
}
function Read-Body {
    Start-Sleep -Milliseconds 600
    $ns = @(Get-Names-AllWindows)
    return @{ names = $ns; body = ($ns -join "`n") }
}

# 今日 +N 发放条目（旧明细信号，领取后积分明细里仍应出现）
$entryPattern = "每日积分发放\s*\n" + [regex]::Escape($Today) +
    "\s+00:00\s*·\s*有效期至\s+" + [regex]::Escape($expectedExpiry) +
    "\s+24:00\s*\n\+" + [regex]::Escape([string]$ExpectedAmount) + '(?:\s|$)'

$state = Read-Body
$names = $state.names
$body = $state.body

# 2) 已领取判定：明细今日 +N 条目，或界面的「已领取」态，或「积分已到账」到账态
#    （2026-12-12 实测：点「领取积分」成功后客户端显示「积分已到账 / 消耗 0 积分」，
#    旧逻辑只认「已领取」漏了这个信号 → 领取成功却误报 pending/failed、漏记账。）
function Test-AlreadyClaimed {
    if ([regex]::Match($body, $entryPattern).Success) { return $true }
    # 「积分已到账」是领取成功后的明确到账态，单独即可判成功（带「消耗 N 积分」一起出现）
    if ($body -match "积分已到账") { return $true }
    if ($body -match "今日积分已领取|已领取|今日已领") {
        $btn = Find-ElementByName "^领取积分$" $true
        if (-not $btn) { return $true }
    }
    return $false
}

# 3) 滑块安全验证：一旦出现，立即停止并交还人工，绝不模拟/绕过
if ($body -match "请完成安全验证|请按住滑块|拖动滑块|滑块验证|安全验证") {
    Save-Result "manual" ("需要人工处理：客户端弹出滑块安全验证，请在客户端里拖动滑块完成领取（本脚本不模拟/不绕过验证）。完成后再执行 credit.py record xiaohuanxiong claimed $ExpectedAmount 入账")
}

# 4) 已领取 → 成功
if (Test-AlreadyClaimed) {
    $entry = [regex]::Match($body, $entryPattern)
    if ($entry.Success) {
        Save-Result "ok" ("客户端积分明细确认：$Today 00:00 发放 +$ExpectedAmount，有效期至 $expectedExpiry 24:00 [granted] $ExpectedAmount")
    }
    Save-Result "already" ("客户端显示今日积分已领取（未在明细匹配到今日 +$ExpectedAmount 条目，按界面「已领取」态判成功）[granted] $ExpectedAmount")
}

# 5) 待领取 → 点「领取积分」，随后只判断「出滑块」或「已领取」，不判定其他成功
$claimBtn = Find-ElementByName "^领取积分$" $true
if ($claimBtn) {
    $clicked = Invoke-Element $claimBtn
    # 等待领取结果（滑块验证 / 已领取 / 积分已到账 / 明细条目）。25s：00:13 那轮
    # 15s 没等到「已领取」其实已到账，放宽窗口降低误报 pending。
    $waitDeadline = (Get-Date).AddSeconds(25)
    while ((Get-Date) -lt $waitDeadline) {
        Start-Sleep -Seconds 1
        $state = Read-Body
        $names = $state.names
        $body = $state.body
        if ($body -match "请完成安全验证|请按住滑块|拖动滑块|滑块验证|安全验证") {
            Save-Result "manual" ("需要人工处理：客户端弹出滑块安全验证，请在客户端里拖动滑块完成领取（本脚本不模拟/不绕过验证）。完成后再执行 credit.py record xiaohuanxiong claimed $ExpectedAmount 入账")
        }
        if (Test-AlreadyClaimed) {
            $entry = [regex]::Match($body, $entryPattern)
            if ($entry.Success) {
                Save-Result "ok" ("已点击「领取积分」并确认明细：$Today 00:00 发放 +$ExpectedAmount，有效期至 $expectedExpiry 24:00 [granted] $ExpectedAmount")
            }
            Save-Result "already" ("已点击「领取积分」，界面显示今日积分已领取 [granted] $ExpectedAmount")
        }
    }
    $nearby = @($names | Where-Object { $_ -match "领取|积分|到账|安全|滑块|^\+" } | Select-Object -Last 12) -join " | "
    Save-Result "pending" ("已点击「领取积分」，但未在 25s 内确认结果（既未出滑块、也未显示已领取/积分已到账）；当前页面: " + $nearby + "。请人工确认领取状态")
}

# 6) 找不到「领取积分」按钮，也无已领取证据 —— 安全放弃，不重启客户端
$nearbyAll = @($names | Select-Object -Last 20) -join " | "
Save-Result "pending" ("未找到可点击的「领取积分」按钮，也无「今日已领取」证据（可能 a11y 树未就绪或页面改版）；本脚本不重启客户端。请手动打开客户端积分页确认领取状态后用 credit.py record 入账。当前可见: " + $nearbyAll)
