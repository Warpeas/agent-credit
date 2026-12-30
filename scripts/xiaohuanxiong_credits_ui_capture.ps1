# 商汤小浣熊积分明细「只读采集」——附加已运行客户端 → 展开积分明细 → 读全部控件名。
#
# 只做三件事：附加窗口、点一次「可用积分: N」展开明细、把控件名原样吐给 Python 解析。
# 绝不点「领取积分 / 签到 / 兑换 / 充值 / 立即 / 购买 / 确认 / 提交 / 删除」，
# 不启动、不重启、不强杀客户端（拉起与收尾由 Python 侧按 PID 差集处理）。
#
# 为什么用控件名而不是截图 OCR：2026-12-11 起 ui_claim_xiaohuanxiong.ps1 已验证
# 明细区在 UIA 里就是三行一组（「每日积分发放」「YYYY-MM-DD 00:00 · 有效期至
# MM-DD 24:00」「+300」），比 OCR 稳且不用认字。解析严格按这个排版，
# 认不出的行由 Python 侧记成 unparsed（带原因），绝不猜。
#
# 退出码：0=读到明细  2=没窗口/未登录/明细没展开（都不是故障）  1=异常
param(
    [Parameter(Mandatory = $true)][string]$ProcessMatch,
    [string]$WindowTitle = "",
    [string]$OutFile = "",
    [int]$WaitSeconds = 45,
    [int]$PanelSeconds = 20
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
. (Join-Path $PSScriptRoot "visible_input_lib.ps1")
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

# 只读红线：这些名字的控件一律不点（本脚本唯一允许点的目标是「可用积分: N」）
$Forbidden = @("领取", "签到", "兑换", "充值", "立即", "购买", "确认", "提交", "删除", "邀请")
# 入口也接受占位符「可用积分: —」（2026-12-30：页面先渲染占位符、明细异步加载，
# 只认数字会判成「找不到入口」而整轮采不到）。
$BalancePattern = "^可用积分\s*[:：]?\s*(?:[\d,]+|[—–-])\s*$"
$LoginPattern = "^(登录|注册/登录|立即登录|无法返回客户端？使用兼容登录)$"

$script:Names = @()
$script:Detail = ""

function Save-Result([string]$status, [string]$detail, [int]$code) {
    $script:Detail = $detail
    $panel = ($script:Names -join "`n")
    $payload = [ordered]@{
        status      = $status
        detail      = $detail
        action      = "credits-detail-readonly"
        captured_at = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
        window      = $null
        panel_open  = [bool](($panel -match "积分构成") -and ($panel -match "积分明细"))
        login_page  = [bool]($script:Names | Where-Object { $_ -match $LoginPattern })
        balance_line = ""
        forbidden_words = @($Forbidden)
        names       = @($script:Names | Select-Object -First 600)
    }
    $bal = @($script:Names | Where-Object { $_ -match $BalancePattern } | Select-Object -First 1)
    if ($bal.Count -gt 0) { $payload.balance_line = [string]$bal[0] }
    if ($script:Window) {
        try {
            $payload.window = @{
                pid   = $script:Window.Current.ProcessId
                title = [string]$script:Window.Current.Name
                hwnd  = [int64]$script:Window.Current.NativeWindowHandle
            }
        } catch { }
    }
    $json = $payload | ConvertTo-Json -Compress -Depth 6
    if ($OutFile) {
        [System.IO.File]::WriteAllText($OutFile, $json, (New-Object System.Text.UTF8Encoding($false)))
        Write-Output ("#result: status=" + $status + " detail=" + $detail)
    } else {
        Write-Output $json
    }
    exit $code
}

# 1) 等一个可见窗口（不启动客户端；只匹配当前真在屏幕上的窗口）
$deadline = (Get-Date).AddSeconds([Math]::Max(1, $WaitSeconds))
while ($true) {
    $script:Window = Find-VisibleWindow -processMatch $ProcessMatch -titlePattern $WindowTitle
    if ($script:Window) { break }
    if ((Get-Date) -ge $deadline) {
        Save-Result "notfound" ("未找到可见的小浣熊窗口（进程 /" + $ProcessMatch + "/）") 2
    }
    Start-Sleep -Milliseconds 800
}
$hwnd = [IntPtr]$script:Window.Current.NativeWindowHandle
$winPid = $script:Window.Current.ProcessId
Write-Output ("#window: pid=" + $winPid + " title=" + $script:Window.Current.Name)

# 2) 窗口在屏幕上就够了：读明细不需要抢前台，只有真要点击时才置前
Show-WindowOnScreen $hwnd
$renderers = Enable-AccessibilityTree $hwnd
Write-Output ("#a11y renderers=" + $renderers)
$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
if (-not $root) { Save-Result "failed" "无法附加 UI Automation" 1 }

# Electron 的明细常挂在独立顶层窗口上：按进程遍历全部顶层窗口一起收
function Get-Names-AllWindows {
    $agg = New-Object System.Collections.Generic.List[string]
    $wins = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
        [System.Windows.Automation.TreeScope]::Children,
        (New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $winPid)))
    for ($i = 0; $i -lt $wins.Count; $i++) {
        try { foreach ($n in @(Get-UiaNames $wins.Item($i) 400)) { $agg.Add($n) } } catch { }
    }
    foreach ($n in @(Get-UiaNames $root 400)) { $agg.Add($n) }
    return $agg
}

function Read-Body {
    Start-Sleep -Milliseconds 600
    $script:Names = @(Get-Names-AllWindows)
    return ($script:Names -join "`n")
}

$body = Read-Body

# 3) 登录页识别：只有登录入口、没有任何积分证据 → 交由调用方报 NEED_LOGIN
if (-not ($body -match "可用积分|积分构成|积分明细") -and
    ($script:Names | Where-Object { $_ -match $LoginPattern })) {
    Save-Result "login_required" "客户端停在登录页：无「可用积分/积分明细」证据，需要主人手工登录（本脚本不登录）" 2
}

# 4) 明细已展开就直接读
if (($body -match "积分构成") -and ($body -match "积分明细")) {
    Save-Result "ok" ("积分明细已展开，读到 " + $script:Names.Count + " 个控件名") 0
}

# 5) 没展开：点一次「可用积分: N」——只点这一个目标，点不到就如实放弃
$target = Find-ElementByName -processId $winPid -rootEl $root -namePattern $BalancePattern `
    -needEnabled $true -windowHandle $hwnd
if (-not $target) {
    Save-Result "pending" "没找到可点击的「可用积分: N」入口（可能 a11y 未就绪或页面改版），未点击" 2
}
if (($target.Current.Name -match "领取|签到|兑换|充值|购买|确认|提交|删除")) {
    Save-Result "blocked" ("候选控件是「" + $target.Current.Name + "」，属只读红线内，拒绝点击") 2
}
Write-Output ("#click: 展开积分明细「" + $target.Current.Name + "」")
Show-WindowOnScreen $hwnd -Raise
$clicked = Click-ElementHuman $target $hwnd
if (-not $clicked) {
    # 坐标不可用（被遮挡/在滚动区外）时退回 UIA InvokePattern；展开明细不改账户状态
    try {
        $pat = $target.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $pat.Invoke()
        $clicked = $true
        Write-Output "#click: SendInput 落点不可用，改用 UIA InvokePattern 展开明细"
    } catch { }
}
if (-not $clicked) { Save-Result "blocked" "已定位「可用积分」入口但点击未生效，未重试" 2 }

$deadline = (Get-Date).AddSeconds([Math]::Max(3, $PanelSeconds))
while ($true) {
    $body = Read-Body
    if (($body -match "积分构成") -and ($body -match "积分明细")) {
        Save-Result "ok" ("点击「可用积分」后明细已展开，读到 " + $script:Names.Count + " 个控件名") 0
    }
    if ((Get-Date) -ge $deadline) {
        Save-Result "pending" ("点击「可用积分」后 " + $PanelSeconds + "s 内没等到「积分构成/积分明细」") 2
    }
    Start-Sleep -Milliseconds 900
}
