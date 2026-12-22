# 可见窗口 + 真实 SendInput：网页端/客户端签到的统一入口（CLI 版）。
#
# 为什么有它：Playwright/CDP 的 page.click 是脚本层派发，小浣熊的 aliyunCaptcha 直接
#   判成自动化并弹滑块；把窗口真摆到屏幕上、用 SendInput 点控件矩形，才是「人点」的
#   输入来源（2026-12-21 实测网页端 8888→9188，全程无滑块）。点击实现只留一份，
#   在 scripts/visible_input_lib.ps1。
#
# 用法（python 侧统一走 agent_credit/visible_input.py，别直接拼命令行）：
#   -Action text  -WindowTitle '小浣熊'                     读整页正文 + 控件名
#   -Action click -WindowTitle '小浣熊' -NamePattern '积分'   定位控件并 SendInput 点击
#   -Action click ... -ExpectRegex '积分构成' -ExpectSeconds 20
#                                                           点完轮询正文，等到即返回
#   -Action click ... -Method mouse_event                   换老 API 兜底点击
#   -Action click ... -Method uia-invoke                    走 UIA InvokePattern（程序化）
#   -Action click ... -Method dispatch -Methods sendinput,mouse_event,uia-invoke
#                                                           按序逐个尝试，第一个成功即停
# 退出码：0=成功  2=没找到窗口/控件或被遮挡（不是故障）  1=异常
param(
    [ValidateSet("click", "find", "text", "raise", "close")]
    [string]$Action = "click",
    [ValidateSet("sendinput", "mouse_event", "uia-invoke", "dispatch")]
    [string]$Method = "sendinput",
    [string[]]$Methods = @("sendinput", "mouse_event", "uia-invoke"),
    [string]$ProcessMatch = "",
    [string]$WindowTitle = "",
    [string]$NamePattern = "",
    [string]$ExpectRegex = "",
    [int]$WaitSeconds = 30,
    [int]$ExpectSeconds = 20,
    [string]$OutFile = ""
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
. (Join-Path $PSScriptRoot "visible_input_lib.ps1")

# 命令行传 -Methods a,b 时 PowerShell 把整串当一个元素，这里统一拆开
$Methods = @($Methods | ForEach-Object { ([string]$_).Split(",") } | ForEach-Object { $_.Trim() } | Where-Object { $_ })

$script:Window = $null
$script:Element = $null
$script:Text = ""
$script:Names = @()
$script:Note = ""
# 实际生效的方式（dispatch 失败时为空）：故意不复用 -Method 参数变量，
# 那个变量带 ValidateSet，写空串会直接抛 MetadataError
$script:UsedMethod = $Method
$script:Attempts = @()

function Save-Result([string]$status, [string]$detail, [int]$code) {
    $payload = [ordered]@{
        status   = $status
        detail   = $detail
        action   = $Action
        method   = $script:UsedMethod
        attempts = @($script:Attempts)
        note     = $script:Note
        window   = $null
        element  = $null
        text     = ""
        names    = @($script:Names | Select-Object -First 200)
    }
    if ($script:Window) {
        try {
            $payload.window = @{
                pid   = $script:Window.Current.ProcessId
                title = [string]$script:Window.Current.Name
                hwnd  = [int64]$script:Window.Current.NativeWindowHandle
            }
        } catch { }
    }
    if ($script:Element) {
        try {
            $r = $script:Element.Current.BoundingRectangle
            $payload.element = @{
                name = [string]$script:Element.Current.Name
                x    = [int][Math]::Round($r.X)
                y    = [int][Math]::Round($r.Y)
                w    = [int][Math]::Round($r.Width)
                h    = [int][Math]::Round($r.Height)
            }
        } catch { }
    }
    if ($script:Text) {
        $payload.text = if ($script:Text.Length -gt 20000) { $script:Text.Substring(0, 20000) } else { $script:Text }
    }
    $json = $payload | ConvertTo-Json -Compress -Depth 6
    if ($OutFile) {
        [System.IO.File]::WriteAllText($OutFile, $json, (New-Object System.Text.UTF8Encoding($false)))
        # 正文可能上万字：只回显一行摘要，避免把签到日志刷爆；完整结果在 -OutFile 里
        Write-Output ("#result: status=" + $status + " detail=" + $detail)
    } else {
        Write-Output $json
    }
    exit $code
}

# 1) 等窗口出现（默认浏览器可能是 Edge/Quark/Chrome，进程名不写死）
$deadline = (Get-Date).AddSeconds([Math]::Max(1, $WaitSeconds))
while ($true) {
    $script:Window = Find-VisibleWindow -processMatch $ProcessMatch -titlePattern $WindowTitle
    if ($script:Window) { break }
    if ((Get-Date) -ge $deadline) {
        Save-Result "notfound" ("未找到可见窗口（标题 /" + $WindowTitle + "/，进程 /" + $ProcessMatch + "/）") 2
    }
    Start-Sleep -Milliseconds 800
}
$hwnd = [IntPtr]$script:Window.Current.NativeWindowHandle
$winPid = $script:Window.Current.ProcessId
$winTitle = [string]$script:Window.Current.Name

# 2) 窗口就在屏幕上、开无障碍树（绝不停放屏外）；只有要点击时才抢前台
$needRaise = ($Action -eq "click" -or $Action -eq "raise")
Show-WindowOnScreen $hwnd -Raise:$needRaise
$renderers = Enable-AccessibilityTree $hwnd
$script:Note = "pid=$winPid renderers=$renderers title=$winTitle"
Write-Output "#window: $($script:Note)"
$root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
if (-not $root) { Save-Result "failed" "无法附加 UI Automation" 1 }

if ($Action -eq "raise") {
    $script:Text = [string](Get-UiaText $root)
    Save-Result "ok" "窗口已置前" 0
}

if ($Action -eq "close") {
    # 收尾只关「本次自己拉起的可见窗口」：走 .NET 标准的 CloseMainWindow（等于点窗口
    # 右上角关闭，浏览器自己决定是否提示），不做任何窗口消息注入、也不按映像名批量杀。
    # 2026-12-22：旧实现 PostMessage 一被接受就报 ok，不复查窗口是否真消失——Edge 多标签
    # 窗口会弹「您要关闭所有选项卡吗？」确认框，窗口一直挂着还以为关掉了。
    # 现在：请求关闭 → 等窗口真消失 → 若还在，找确认框的「全部关闭」点一下 → 再等；
    # 仍关不掉就返回 blocked（调用方会重试/如实写日志）。
    $closed = $false
    try { $closed = (Get-Process -Id $winPid -ErrorAction Stop).CloseMainWindow() } catch { }
    if (-not $closed) { Save-Result "blocked" "窗口不接受关闭请求（可能已关闭或被占用）" 2 }
    $gone = $false
    for ($i = 0; $i -lt 12; $i++) {
        Start-Sleep -Milliseconds 500
        if (-not [VisibleWinNative]::IsWindow($hwnd)) { $gone = $true; break }
    }
    if ($gone) { Save-Result "ok" "已关闭本次打开的窗口" 0 }
    # 没消失：大概率是 Edge「关闭含多个标签页的窗口」确认框（同进程、可能独立顶层窗口）
    $confirmPatterns = @("^(全部关闭|关闭全部|全部关闭并退出|关闭所有选项卡|关闭所有标签页|Close all|Close all tabs)$")
    foreach ($cp in $confirmPatterns) {
        $btn = $null
        try { $btn = Find-ElementByName -processId $winPid -rootEl $root -namePattern $cp -needEnabled $true } catch { }
        if (-not $btn) { continue }
        $clicked = $false
        try { $clicked = Invoke-ClickByUiaPattern $btn $hwnd } catch { }
        if (-not $clicked) { try { $clicked = Click-ElementHuman $btn $hwnd } catch { } }
        if ($clicked) {
            Write-Output ("#click: 关闭确认框「" + $btn.Current.Name + "」")
            for ($i = 0; $i -lt 12; $i++) {
                Start-Sleep -Milliseconds 500
                if (-not [VisibleWinNative]::IsWindow($hwnd)) { $gone = $true; break }
            }
        }
        if ($gone) { break }
    }
    if ($gone) { Save-Result "ok" "已关闭本次打开的窗口（已确认多标签页关闭确认框）" 0 }
    Save-Result "blocked" "窗口仍在：关闭请求已发出但窗口未消失（可能是多标签页关闭确认/页面拦截）" 2
}

if ($Action -eq "text") {
    $script:Text = [string](Get-UiaText $root)
    $script:Names = @(Get-UiaNames $root)
    Save-Result "ok" "已读取窗口正文与控件名" 0
}

# 3) 找控件：网页是懒渲染，等一会儿再说；每轮重开一次无障碍树
$el = $null
$deadline = (Get-Date).AddSeconds([Math]::Max(1, $WaitSeconds))
while ($true) {
    $el = Find-ElementByName -processId $winPid -rootEl $root -namePattern $NamePattern -needEnabled $true -windowHandle $hwnd
    if ($el) { break }
    if ((Get-Date) -ge $deadline) { break }
    Start-Sleep -Milliseconds 900
    [void](Enable-AccessibilityTree $hwnd)
}
if (-not $el) {
    $script:Names = @(Get-UiaNames $root)
    $script:Text = [string](Get-UiaText $root)
    $sample = @($script:Names | Select-Object -First 60) -join " | "
    Save-Result "notfound" ("未找到控件 /" + $NamePattern + "/；当前可见控件: " + $sample) 2
}
$script:Element = $el

if ($Action -eq "find") {
    $script:Text = [string](Get-UiaText $root)
    Save-Result "ok" ("找到控件：" + $el.Current.Name) 0
}

# 4) 点击（UIA 只负责定位）：默认 SendInput；-Method 可换方式或用调度器逐个试
$clicked = $false
if ($Method -eq "dispatch") {
    $res = Invoke-ClickDispatch $el $hwnd $Methods
    $script:UsedMethod = [string]$res.method
    $script:Attempts = @($res.attempts)
    $clicked = [bool]$res.ok
} elseif ($Method -eq "mouse_event") {
    $script:Attempts = @("mouse_event")
    $clicked = Invoke-ClickByMouseEvent $el $hwnd
} elseif ($Method -eq "uia-invoke") {
    $script:Attempts = @("uia-invoke")
    $clicked = Invoke-ClickByUiaPattern $el $hwnd
} else {
    $script:Attempts = @("sendinput")
    $clicked = Click-ElementHuman $el $hwnd
}
if (-not $clicked) {
    $script:Text = [string](Get-UiaText $root)
    Save-Result "blocked" ("控件已定位（" + $el.Current.Name + "），但点击未生效（方式：" + $Method + "）") 2
}
Write-Output ("#click: " + $script:UsedMethod + " 已点击「" + $el.Current.Name + "」")

if (-not $ExpectRegex) {
    Start-Sleep -Milliseconds 800
    $script:Text = [string](Get-UiaText $root)
    Save-Result "ok" "已点击" 0
}

# 5) 点完等界面反馈（网页面板/领取结果都是异步渲染）
$deadline = (Get-Date).AddSeconds([Math]::Max(1, $ExpectSeconds))
while ($true) {
    Start-Sleep -Milliseconds 900
    $script:Text = [string](Get-UiaText $root)
    if ($script:Text -and ($script:Text -match $ExpectRegex)) {
        Save-Result "ok" ("已点击并等到界面反馈 /" + $ExpectRegex + "/") 0
    }
    if ((Get-Date) -ge $deadline) {
        Save-Result "pending" ("已点击，但 " + $ExpectSeconds + "s 内没等到 /" + $ExpectRegex + "/") 2
    }
}
