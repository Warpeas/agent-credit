# Xiaohuanxiong desktop claim (2026-12-21 统一输入层版).
#
# 旧机制：打开已登录客户端即发当日积分，无签到按钮 —— 只需核对积分明细里今日 +300
#   发放条目与 7 天有效期。
# 新机制（2026-12-11 实测）：客户端出现「领取积分」按钮（今日积分待领取，24:00 前
#   领取、领取后可用 7 天）；点击后可能弹滑块安全验证。本脚本只负责「点一下领取」，
#   把滑块交还人工，绝不模拟/绕过验证（SAFETY 红线）。出滑块返回 status=manual。
#
# 点击统一走共享输入层 scripts/visible_input_lib.ps1（与网页端同一份实现）：
#   UIA 只负责定位控件矩形，落点用 SendInput（真实输入队列）+ 拟人轨迹。
#   小浣熊把鼠标事件式的程序化点击/InvokePattern 判成自动化并弹滑块，人用真鼠标
#   点则不弹（2026-12-21 网页端 8888→9188 实测），所以点击实现只留一份。
#
# 安全（2026-12-11 拆雷）：本脚本一律不 Stop-Process / taskkill / Start-Process
#   客户端，也不把窗口停到屏外（共享层会把屏外窗口挪回主屏）。关闭「本次新拉起实例」
#   的收尾统一交给 Python 侧按 PID 差集做。a11y 树不可用/找不到控件时安全放弃。
param(
    [Parameter(Mandatory = $true)][string]$ProcessMatch,
    [string]$OutFile = "",
    [string]$Today = "",
    [int]$ExpectedAmount = 300,
    [int]$WaitSeconds = 45
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Drawing
# 输入层（DPI 感知、UIA 定位、SendInput 拟人点击、窗口置前/回屏）全在这里
. (Join-Path $PSScriptRoot "visible_input_lib.ps1")
# 共享弹窗规则（单一事实源 popup_rules.json）
. (Join-Path $PSScriptRoot "common_popup.ps1")
Add-Type @"
using System; using System.Runtime.InteropServices;
public static class XhsPopupKey {
  [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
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
# 「领取积分」按钮的控件名（2026-12-19：兼容签到文案的几种写法）
$ClaimPattern = "^(领取积分|立即签到|签到领取|签到领积分|领取)$"
# 积分页入口（2026-12-30 实测：领取入口已从首页挪到「资源用量/积分页」，
# 首页只剩侧栏账户卡）。点「可用积分 N」进积分页；余额未渲染完的占位符
# 「可用积分: —」同样算入口。
$PointsEntryPattern = "^可用积分\s*[:：]?\s*([\d,]+|[—–-])\s*$"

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

# 窗口就在屏幕上（屏外会被挪回主屏），并置前——随后要真实点击
Show-WindowOnScreen $proc.MainWindowHandle -Raise
$root = [System.Windows.Automation.AutomationElement]::FromHandle($proc.MainWindowHandle)
if (-not $root) { Save-Result "failed" "无法附加 UI Automation（不重启客户端，请手动打开积分页后重试）" }

# 0) 打开 Electron 的无障碍树（2026-12-19）：Electron 默认不暴露网页内容，
#    给渲染子窗发 WM_GETOBJECT 后 UIA 才能按控件名找到「领取积分」。
$renderers = Enable-AccessibilityTree $proc.MainWindowHandle
Write-Output "#a11y renderers=$renderers"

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
    $wins = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
        [System.Windows.Automation.TreeScope]::Children,
        (New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $proc.Id)))
    for ($i = 0; $i -lt $wins.Count; $i++) {
        try { foreach ($n in @(Get-Names $wins.Item($i))) { $agg.Add($n) } } catch { }
    }
    foreach ($n in @(Get-Names $root)) { $agg.Add($n) }
    return $agg
}
# 在这个客户端进程里按控件名找控件（定位交给共享层，点击也交给共享层）
function Find-ClaimElement([string]$namePattern, [bool]$needEnabled) {
    return Find-ElementByName -processId $proc.Id -rootEl $root -namePattern $namePattern `
        -needEnabled $needEnabled -windowHandle $proc.MainWindowHandle
}
# 优先用 UIA 触发（InvokePattern），只在拿不到坐标时作为兜底
function Invoke-Element($el) {
    try {
        $pat = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $pat.Invoke()
        return $true
    } catch { return $false }
}
function Read-Body {
    Start-Sleep -Milliseconds 600
    $ns = @(Get-Names-AllWindows)
    return @{ names = $ns; body = ($ns -join "`n") }
}

# 2027-01-01：启动弹窗（如「小浣熊年度总结 / 我的 2026 × 小浣熊」遮罩）会吞掉
# 「领取积分」点击——01:40 那轮 UIA 点了按钮却 25s 无变化，关掉弹窗后一次即到账。
# UIA 控件名优先；没有明确关闭控件名时按 ESC 兜底，绝不盲点猜坐标。
function Close-PopupModals {
    for ($round = 1; $round -le 2; $round++) {
        $state = Read-Body
        $objs = @($state.names | ForEach-Object { @{ text = $_; x = -1; y = -1; w = 0; h = 0 } })
        $hit = Find-PopupOverlay $objs
        if (-not $hit) { return $false }
        $closeName = [regex]::Escape($hit.Kind)
        $btn = Find-ClaimElement ("^" + $closeName + "$") $true
        if (-not $btn) {
            $btn = Find-ClaimElement '^(关闭|跳过|我知道了|以后再说|稍后再说|不再提示)$' $true
        }
        if ($btn) {
            Write-Output ("#popup: 关闭「" + $hit.Marker.text + "」via「" + $btn.Current.Name + "」")
            [void](Click-ElementHuman $btn $proc.MainWindowHandle)
        } else {
            Write-Output ("#popup: 「" + $hit.Marker.text + "」无关闭控件名，ESC 兜底")
            [XhsPopupKey]::keybd_event(0x1B, 0, 0, [UIntPtr]::Zero)
            Start-Sleep -Milliseconds 60
            [XhsPopupKey]::keybd_event(0x1B, 0, 2, [UIntPtr]::Zero)
        }
        Start-Sleep -Milliseconds 1200
        $after = Read-Body
        if (-not (Find-PopupMarker @($after.names | ForEach-Object { @{ text = $_; x = -1; y = -1; w = 0; h = 0 } }))) {
            return $true
        }
    }
    return $false
}

# 今日 +N 发放条目（旧明细信号，领取后积分明细里仍应出现）
$entryPattern = "每日积分发放\s*\n" + [regex]::Escape($Today) +
    "\s+00:00\s*·\s*有效期至\s+" + [regex]::Escape($expectedExpiry) +
    "\s+24:00\s*\n\+" + [regex]::Escape([string]$ExpectedAmount) + '(?:\s|$)'

[void](Close-PopupModals)
$state = Read-Body
$names = $state.names
$body = $state.body

# 2) 已领取判定：明细今日 +N 条目，或界面的「已领取」态，或「积分已到账」到账态
#    （2026-12-12 实测：点「领取积分」成功后客户端显示「积分已到账 / 消耗 0 积分」）
function Test-AlreadyClaimed {
    if ([regex]::Match($body, $entryPattern).Success) { return $true }
    if ($body -match "积分已到账") { return $true }
    if ($body -match "每日积分已领取|今日积分已领取|已领取|今日已领") {
        $btn = Find-ClaimElement $ClaimPattern $true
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

# 4.5) 入口在积分页（2026-12-30 实测：首页已没有「领取积分」，入口挪到
#      「资源用量/积分页」）。首页认不出待领取就先点「可用积分 N」进去再看一次；
#      进不去就如实放弃，不盲点。只点账户卡，绝不点领取/兑换以外的任何东西。
$claimBtn = Find-ClaimElement $ClaimPattern $true
if (-not $claimBtn) {
    [void](Close-PopupModals)
    $state = Read-Body
    $names = $state.names
    $body = $state.body
    $claimBtn = Find-ClaimElement $ClaimPattern $true
}
if (-not $claimBtn) {
    $pointsEntry = Find-ClaimElement $PointsEntryPattern $true
    if ($pointsEntry) {
        Write-Output ("#points: 首页没有领取入口，点「" + $pointsEntry.Current.Name + "」进积分页")
        $opened = Click-ElementHuman $pointsEntry $proc.MainWindowHandle
        if (-not $opened) { $opened = Invoke-Element $pointsEntry }
        if ($opened) {
            Start-Sleep -Milliseconds 1500
            $state = Read-Body
            $names = $state.names
            $body = $state.body
            if ($body -match "请完成安全验证|请按住滑块|拖动滑块|滑块验证|安全验证") {
                Save-Result "manual" ("需要人工处理：客户端弹出滑块安全验证，请在客户端里拖动滑块完成领取（本脚本不模拟/不绕过验证）。完成后再执行 credit.py record xiaohuanxiong claimed $ExpectedAmount 入账")
            }
            if (Test-AlreadyClaimed) {
                $entry = [regex]::Match($body, $entryPattern)
                if ($entry.Success) {
                    Save-Result "ok" ("积分页确认明细：$Today 00:00 发放 +$ExpectedAmount，有效期至 $expectedExpiry 24:00 [granted] $ExpectedAmount")
                }
                Save-Result "already" ("积分页显示今日积分已领取 [granted] $ExpectedAmount")
            }
            $claimBtn = Find-ClaimElement $ClaimPattern $true
        }
    }
}

# 5) 待领取 → UIA 定位「领取积分」+ SendInput 真实点击（与网页端同一份输入层）；
#    随后只判断「出滑块」或「已领取」，不判定其他成功
if ($claimBtn) {
    $how = "UIA 定位 + SendInput 拟人点击"
    if (-not (Click-ElementHuman $claimBtn $proc.MainWindowHandle)) {
        Write-Output "#claim: 坐标不可用或被遮挡，退回 UIA InvokePattern"
        if (-not (Invoke-Element $claimBtn)) {
            Save-Result "pending" ("找到「领取积分」按钮，但落点不在客户端最上层且 Invoke 也失败；为避免盲点本次未点击，请人工确认领取状态")
        }
        $how = "UIA InvokePattern（无可用坐标）"
    } else {
        Start-Sleep -Milliseconds ([int](Get-Rand 900 1600))
    }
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
                Save-Result "ok" ("已通过$how触发「领取积分」并确认明细：$Today 00:00 发放 +$ExpectedAmount，有效期至 $expectedExpiry 24:00 [granted] $ExpectedAmount")
            }
            Save-Result "already" ("已通过$how触发「领取积分」，界面显示今日积分已领取 [granted] $ExpectedAmount")
        }
    }
    $nearby = @($names | Where-Object { $_ -match "领取|积分|到账|安全|滑块|^\+" } | Select-Object -Last 12) -join " | "
    Save-Result "pending" ("已通过$how触发「领取积分」，但未在 25s 内确认结果（既未出滑块、也未显示已领取/积分已到账）；当前页面: " + $nearby + "。请人工确认领取状态")
}

# 6) 找不到「领取积分」按钮，也无已领取证据 —— 安全放弃，不重启客户端
$nearbyAll = @($names | Select-Object -Last 20) -join " | "
Save-Result "pending" ("未找到可点击的「领取积分」按钮，也无「今日已领取」证据（可能 a11y 树未就绪或页面改版）；本脚本不重启客户端。请手动打开客户端积分页确认领取状态后用 credit.py record 入账。当前可见: " + $nearbyAll)
