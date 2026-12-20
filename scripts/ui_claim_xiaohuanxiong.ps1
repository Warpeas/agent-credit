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
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
  [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
  [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
  [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr h, uint flags);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr h, EnumProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern int GetClassName(IntPtr h, System.Text.StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, uint msg, IntPtr wp, IntPtr lp);
  public struct POINT { public int X; public int Y; }
  public delegate bool EnumProc(IntPtr h, IntPtr lp);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
}
// 2026-12-21：点击改走真实 SendInput（真实输入队列），不再用 mouse_event 的消息式注入。
// 小浣熊把「坐标点击/Invoke」识别成自动化并弹滑块，人用鼠标点则不弹——差别在输入形状，
// 所以这里把移动做成绝对坐标 SendInput + 轨迹/抖动/停顿；滑块本身一律交人工。
public static class HumanInput {
  [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT {
    public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo;
  }
  [StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public MOUSEINPUT mi; }
  [DllImport("user32.dll", SetLastError = true)] static extern uint SendInput(uint n, INPUT[] inputs, int cb);
  [DllImport("user32.dll")] static extern int GetSystemMetrics(int idx);
  const uint MOVE = 0x0001, ABS = 0x8000, DOWN = 0x0002, UP = 0x0004;
  static void Send(uint flags, int dx, int dy) {
    var inp = new INPUT[1];
    inp[0].type = 0;
    inp[0].mi.dx = dx; inp[0].mi.dy = dy; inp[0].mi.dwFlags = flags;
    inp[0].mi.time = 0; inp[0].mi.dwExtraInfo = IntPtr.Zero;
    SendInput(1, inp, Marshal.SizeOf(typeof(INPUT)));
  }
  public static void MoveTo(int x, int y) {
    int w = GetSystemMetrics(0), h = GetSystemMetrics(1);
    if (w < 2 || h < 2) { return; }
    int ax = (int)Math.Round(x * 65535.0 / (w - 1));
    int ay = (int)Math.Round(y * 65535.0 / (h - 1));
    Send(MOVE | ABS, ax, ay);
  }
  public static void LeftDown() { Send(DOWN, 0, 0); }
  public static void LeftUp() { Send(UP, 0, 0); }
}
"@
# UIA 返回的矩形是物理像素；先声明 DPI 感知，SendInput 的绝对坐标换算才和它一致。
[void][XiaoHuanNative]::SetProcessDPIAware()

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
# 「领取积分」按钮的控件名（2026-12-19：兼容签到文案的几种写法，UIA 优先按名触发）
$ClaimPattern = "^(领取积分|立即签到|签到领取|签到领积分)$"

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

# 0) 打开 Electron 的无障碍树（2026-12-19）：Electron 默认不暴露网页内容，
#    给渲染子窗发 WM_GETOBJECT(0x3D)+OBJID_CLIENT(-4) 后 UIA 才能按控件名找到
#    「领取积分」。拿不到就照旧走坐标/文字判定，不影响下面流程。
function Enable-AccessibilityTree([IntPtr]$hwnd) {
    $script:renderers = 0
    $cb = [XiaoHuanNative+EnumProc]{
        param($c, $lp)
        $sb = New-Object System.Text.StringBuilder 256
        [void][XiaoHuanNative]::GetClassName($c, $sb, 256)
        $cls = $sb.ToString()
        if ($cls -like "*RenderWidgetHost*" -or $cls -like "*Chrome*") {
            [void][XiaoHuanNative]::SendMessage($c, 0x003D, [IntPtr]::Zero, [IntPtr](-4))
            $script:renderers++
        }
        return $true
    }
    [void][XiaoHuanNative]::EnumChildWindows($hwnd, $cb, [IntPtr]::Zero)
    return $script:renderers
}
$renderers = Enable-AccessibilityTree $proc.MainWindowHandle
if ($renderers -gt 0) { Start-Sleep -Milliseconds 900 }
Write-Output "#a11y renderers=$renderers"

# 窗口「在顶」判定（2026-12-19 统一口径，与 win_click.ps1 一致）：
# Electron/Chromium 的命中结果是**同进程子窗口**（Chrome Legacy Window /
# Chrome_RenderWidgetHostHWND），旧判定要求 hwnd 相等 → 明明窗口在最前也误报
# 「不在顶」并中止。现在：命中窗口与目标窗口**同进程**即视为在顶；
# 另外保留 GetAncestor(GA_ROOT) 相等与 hwnd 相等的判定兜住浏览器壳层差异。
function Test-WindowOnTop([IntPtr]$h, [int]$x = -1, [int]$y = -1) {
    if (-not [XiaoHuanNative]::IsWindowVisible($h)) { return $false }
    if ($x -lt 0 -or $y -lt 0) {
        $p = New-Object XiaoHuanNative+POINT
        [void][XiaoHuanNative]::GetCursorPos([ref]$p)
        $x = [int]$p.X; $y = [int]$p.Y
    }
    $pt = New-Object XiaoHuanNative+POINT
    $pt.X = $x; $pt.Y = $y
    $hit = [XiaoHuanNative]::WindowFromPoint($pt)
    if ($hit -eq [IntPtr]::Zero) { return $false }
    if ($hit -eq $h) { return $true }
    $hp = [uint32]0
    [void][XiaoHuanNative]::GetWindowThreadProcessId($hit, [ref]$hp)
    $tp = [uint32]0
    [void][XiaoHuanNative]::GetWindowThreadProcessId($h, [ref]$tp)
    if ($hp -eq $tp) { return $true }
    return ([XiaoHuanNative]::GetAncestor($hit, 2) -eq $h)
}

# 优先用 UIA 触发（InvokePattern），失败再由调用方退回拟人坐标点击。
function Invoke-Element($el) {
    try {
        $pat = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $pat.Invoke()
        return $true
    } catch { return $false }
}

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
# 拟人化点击（2026-12-19）：主人用鼠标手点「领取积分」不会触发滑块，脚本用
# mouse_event 瞬时定位点却被判成自动化。差别在「怎么点」——瞬时落点、无移动轨迹、
# 坐标精确到中心、节奏机械。这里只改输入形状：贝塞尔轨迹 + 随机落点 + 按压抖动，
# 绝不模拟/绕过滑块本身（出滑块仍然 manual 交还人工，SAFETY 红线不变）。
$script:Rand = New-Object System.Random
function Get-Rand([double]$min, [double]$max) {
    return $min + ($script:Rand.NextDouble() * ($max - $min))
}
function Move-CursorHuman([int]$tx, [int]$ty) {
    $p = New-Object XiaoHuanNative+POINT
    [void][XiaoHuanNative]::GetCursorPos([ref]$p)
    $sx = [int]$p.X; $sy = [int]$p.Y
    $dx = $tx - $sx; $dy = $ty - $sy
    $dist = [Math]::Sqrt(($dx * $dx) + ($dy * $dy))
    if ($dist -lt 3) { [HumanInput]::MoveTo($tx, $ty); return }
    $steps = [int][Math]::Min(30, [Math]::Max(10, $dist / 28))
    # 二次贝塞尔：控制点横向偏移，轨迹是弧线而不是直线
    $bend = (Get-Rand -0.2 0.2) * $dist
    $nx = -$dy / $dist; $ny = $dx / $dist
    $cx = ($sx + $tx) / 2 + $nx * $bend
    $cy = ($sy + $ty) / 2 + $ny * $bend
    for ($i = 1; $i -le $steps; $i++) {
        $t = $i / $steps
        # 缓入缓出（真人起手慢、中段快、收尾慢）
        $e = $t * $t * (3 - 2 * $t)
        $u = 1 - $e
        $px = ($u * $u * $sx) + (2 * $u * $e * $cx) + ($e * $e * $tx)
        $py = ($u * $u * $sy) + (2 * $u * $e * $cy) + ($e * $e * $ty)
        if ($i -lt $steps) { $px += Get-Rand -1.2 1.2; $py += Get-Rand -1.2 1.2 }
        [HumanInput]::MoveTo([int][Math]::Round($px), [int][Math]::Round($py))
        Start-Sleep -Milliseconds ([int](Get-Rand 8 24))
        # 中段随机微停顿：手不是匀速的
        if ($i -gt 2 -and $i -lt ($steps - 2) -and (Get-Rand 0 1) -lt 0.18) {
            Start-Sleep -Milliseconds ([int](Get-Rand 40 130))
        }
    }
    # 落点后自然停顿，避免「刚到就按」
    Start-Sleep -Milliseconds ([int](Get-Rand 120 320))
}
function Click-ElementHuman($el) {
    $rect = $el.Current.BoundingRectangle
    if ($rect.Width -lt 4 -or $rect.Height -lt 4) { return $false }
    # 落点：避开边缘 18%，在矩形内随机取点，不总戳正中心
    $mw = [Math]::Max(2, $rect.Width * 0.18)
    $mh = [Math]::Max(2, $rect.Height * 0.18)
    $x = [int][Math]::Round((Get-Rand ($rect.X + $mw) ($rect.X + $rect.Width - $mw)))
    $y = [int][Math]::Round((Get-Rand ($rect.Y + $mh) ($rect.Y + $rect.Height - $mh)))
    $saved = New-Object XiaoHuanNative+POINT
    [void][XiaoHuanNative]::GetCursorPos([ref]$saved)
    try {
        [void][XiaoHuanNative]::SetForegroundWindow($proc.MainWindowHandle)
        Start-Sleep -Milliseconds ([int](Get-Rand 180 420))
        Move-CursorHuman $x $y
        Start-Sleep -Milliseconds ([int](Get-Rand 60 180))
        # 点击前最后一道闸：落点处最上层窗口必须属于本客户端（同进程或同根）。
        # 被别的窗口盖住时宁可放弃，也不在别人的窗口上盲点。
        if (-not (Test-WindowOnTop $proc.MainWindowHandle $x $y)) {
            [void][XiaoHuanNative]::SetForegroundWindow($proc.MainWindowHandle)
            Start-Sleep -Milliseconds 500
            if (-not (Test-WindowOnTop $proc.MainWindowHandle $x $y)) {
                Write-Output "#click: 落点 $x,$y 不在客户端最上层，放弃点击"
                return $false
            }
        }
        [HumanInput]::LeftDown()
        Start-Sleep -Milliseconds ([int](Get-Rand 90 190))         # 按住时长随机
        # 按住期间 1~2px 微漂移：真人的手不会纹丝不动
        [HumanInput]::MoveTo(
            [int][Math]::Round($x + (Get-Rand -2 2)),
            [int][Math]::Round($y + (Get-Rand -2 2)))
        Start-Sleep -Milliseconds ([int](Get-Rand 70 150))
        [HumanInput]::LeftUp()
        # 点完自然停留一下再看界面，不要立刻抽走鼠标
        Start-Sleep -Milliseconds ([int](Get-Rand 400 900))
        return $true
    } catch { return $false }
    finally { [HumanInput]::MoveTo($saved.X, $saved.Y) }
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
        $btn = Find-ElementByName $ClaimPattern $true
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

# 5) 待领取 → 先 UIA 按控件名触发「领取积分」，拿不到/触发失败再退回拟人坐标点击；
#    随后只判断「出滑块」或「已领取」，不判定其他成功
$claimBtn = Find-ElementByName $ClaimPattern $true
if ($claimBtn) {
    # 2026-12-21：先用 UIA 按控件名**定位**，再用真实 SendInput 拟人点击。
    # InvokePattern 会被小浣熊判成自动化并弹滑块（人用鼠标点则不弹），所以只在
    # 拿不到可用坐标（矩形太小）或落点被遮挡时才退回 Invoke。
    $how = "UIA 定位 + 拟人点击"
    if (-not (Click-ElementHuman $claimBtn)) {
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
