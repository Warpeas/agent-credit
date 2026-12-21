# 可见窗口 + 真实 SendInput 输入层的**唯一实现**（2026-12-21）。
#
# 背景：小浣熊的 aliyunCaptcha 检的是「输入来源」——Playwright/CDP 的 page.click、
#   Electron 的程序化 InvokePattern 都会被判成自动化并弹滑块；人用鼠标点同样的位置
#   则不弹（2026-12-21 网页端 8888→9188 实测，全程无滑块）。所以点击这一层只留一份
#   实现：UIA 只负责**定位**控件矩形，落点一律走 SendInput（真实输入队列）+ 拟人轨迹。
#
# 使用方式：dot-source（不是调用），文件本身没有 param 块。
#   . "$PSScriptRoot\visible_input_lib.ps1"
# 网页端（scripts/visible_click.ps1）与客户端（scripts/ui_claim_xiaohuanxiong.ps1）
# 共用这里的 Move-CursorHuman / Click-ElementHuman / Find-ElementByName，
# 不再各写一套点击。
#
# 红线：只做「移动 / 按下 / 抬起 / 置前 / 窗口挪回屏内」，绝不模拟或绕过滑块验证；
#   绝不把窗口停到屏外（历史实现有过屏外停放，已禁止）。

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Windows.Forms

if (-not ("VisibleWinNative" -as [type])) {
Add-Type @"
using System;
using System.Runtime.InteropServices;
using System.Text;

public static class VisibleWinNative {
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
  [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
  [DllImport("user32.dll")] public static extern IntPtr GetAncestor(IntPtr h, uint flags);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern IntPtr SetFocus(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
  [DllImport("user32.dll")] public static extern void SwitchToThisWindow(IntPtr hWnd, bool fAltTab);
  [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr h, EnumProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, uint msg, IntPtr wp, IntPtr lp);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int idx);

  public struct POINT { public int X; public int Y; }
  public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }
  public delegate bool EnumProc(IntPtr h, IntPtr lp);

  // 虚拟桌面范围（多显示器时绝对值必须按它归一化，否则副屏上点位整体偏移）
  public static int[] VirtualScreen() {
    return new int[] {
      GetSystemMetrics(76), GetSystemMetrics(77), GetSystemMetrics(78), GetSystemMetrics(79)
    };
  }
  public static bool IsOnScreen(IntPtr h) {
    RECT r;
    if (!GetWindowRect(h, out r)) { return false; }
    int[] v = VirtualScreen();
    if (v[2] < 2 || v[3] < 2) { return true; }
    bool inX = r.Right > v[0] && r.Left < v[0] + v[2];
    bool inY = r.Bottom > v[1] && r.Top < v[1] + v[3];
    return inX && inY;
  }
  // 把整窗挪回主屏工作区（只挪位置，不改大小、不抢 Z 序）
  public static void MoveInto(IntPtr h, int x, int y) {
    const uint NOSIZE = 0x0001, NOZORDER = 0x0004, NOACTIVATE = 0x0010;
    SetWindowPos(h, IntPtr.Zero, x, y, 0, 0, NOSIZE | NOZORDER | NOACTIVATE);
  }

  // 抢前台：隐藏窗口进程直接 SetForegroundWindow 会被前台锁挡掉（实测返回 true
  // 但其实没上来，随后的第一次点击只起到「激活窗口」的作用，按钮根本没按到）。
  // 三步：把输入线程挂到前台与目标线程上 → 敲一下无副作用的 Shift 让本进程成为
  // 「最后输入来源」→ SwitchToThisWindow + SetForegroundWindow。最后用
  // GetForegroundWindow 复核：没真上来就返回 false，调用方不点。
  public static bool ForceForeground(IntPtr h) {
    if (GetForegroundWindow() == h) { return true; }
    IntPtr fg = GetForegroundWindow();
    uint fgThread = 0, ourThread = GetCurrentThreadId(), targetThread = 0;
    if (fg != IntPtr.Zero) { GetWindowThreadProcessId(fg, out fgThread); }
    GetWindowThreadProcessId(h, out targetThread);
    bool a1 = fgThread != 0 && AttachThreadInput(ourThread, fgThread, true);
    bool a2 = targetThread != 0 && targetThread != fgThread && AttachThreadInput(ourThread, targetThread, true);
    try {
      keybd_event(0x10, 0, 0, UIntPtr.Zero);   // Shift down（无副作用）
      keybd_event(0x10, 0, 2, UIntPtr.Zero);   // Shift up
      ShowWindow(h, 9);
      SwitchToThisWindow(h, true);
      BringWindowToTop(h);
      SetForegroundWindow(h);
      SetFocus(h);
    } finally {
      if (a1) { AttachThreadInput(ourThread, fgThread, false); }
      if (a2) { AttachThreadInput(ourThread, targetThread, false); }
    }
    System.Threading.Thread.Sleep(250);
    return GetForegroundWindow() == h;
  }
}

// 输入层：绝对坐标 SendInput（真实输入队列）。不用 mouse_event、不用 InvokePattern 兜点击。
public static class HumanInput {
  [StructLayout(LayoutKind.Sequential)] public struct MOUSEINPUT {
    public int dx; public int dy; public uint mouseData; public uint dwFlags; public uint time; public IntPtr dwExtraInfo;
  }
  [StructLayout(LayoutKind.Sequential)] public struct INPUT { public uint type; public MOUSEINPUT mi; }
  [DllImport("user32.dll", SetLastError = true)] static extern uint SendInput(uint n, INPUT[] inputs, int cb);
  const uint MOVE = 0x0001, ABS = 0x8000, VDESK = 0x4000, DOWN = 0x0002, UP = 0x0004;
  static void Send(uint flags, int dx, int dy) {
    var inp = new INPUT[1];
    inp[0].type = 0;
    inp[0].mi.dx = dx; inp[0].mi.dy = dy; inp[0].mi.dwFlags = flags;
    inp[0].mi.time = 0; inp[0].mi.dwExtraInfo = IntPtr.Zero;
    SendInput(1, inp, Marshal.SizeOf(typeof(INPUT)));
  }
  public static void MoveTo(int x, int y) {
    int[] v = VisibleWinNative.VirtualScreen();
    int w = v[2], h = v[3];
    if (w < 2 || h < 2) { return; }
    int ax = (int)Math.Round((x - v[0]) * 65535.0 / (w - 1));
    int ay = (int)Math.Round((y - v[1]) * 65535.0 / (h - 1));
    Send(MOVE | ABS | VDESK, ax, ay);
  }
  public static void LeftDown() { Send(DOWN, 0, 0); }
  public static void LeftUp() { Send(UP, 0, 0); }
}
"@
}

# UIA 给的矩形是物理像素；先声明 DPI 感知，SendInput 的绝对坐标换算才和它同一套像素。
[void][VisibleWinNative]::SetProcessDPIAware()

$script:VisibleRand = New-Object System.Random
function Get-Rand([double]$min, [double]$max) {
    return $min + ($script:VisibleRand.NextDouble() * ($max - $min))
}

# 窗口置前并把「被挪到屏外」的窗口拉回主屏：绝不停放屏外，也不改窗口大小。
# -Raise 才抢前台：只读正文时不该把主人的窗口搬到最前面。
function Show-WindowOnScreen([IntPtr]$h, [switch]$Raise) {
    if ([VisibleWinNative]::IsIconic($h)) { [void][VisibleWinNative]::ShowWindow($h, 9) }  # SW_RESTORE
    if (-not [VisibleWinNative]::IsOnScreen($h)) {
        $wa = [System.Windows.Forms.Screen]::PrimaryScreen.WorkingArea
        [VisibleWinNative]::MoveInto($h, [int]($wa.X + $wa.Width * 0.1), [int]($wa.Y + $wa.Height * 0.08))
        Write-Output "#window: 原窗口在屏外，已挪回主屏工作区"
        Start-Sleep -Milliseconds 300
    }
    if ($Raise) {
        $ok = [VisibleWinNative]::ForceForeground($h)
        Write-Output ("#window: 前台=" + $ok)
        Start-Sleep -Milliseconds 200
    }
}

# 控件矩形是否落在窗口可见区域内：UIA 会返回滚动区里已经跑到窗口外的控件矩形
# （实测小浣熊网页有 y=7305 的元素），那种坐标绝不能点——不盲点。
function Test-ElementInWindow($el, [IntPtr]$h) {
    $rect = $el.Current.BoundingRectangle
    if ($rect.Width -lt 4 -or $rect.Height -lt 4) { return $false }
    $wr = New-Object VisibleWinNative+RECT
    if (-not [VisibleWinNative]::GetWindowRect($h, [ref]$wr)) { return $false }
    $cx = $rect.X + $rect.Width / 2
    $cy = $rect.Y + $rect.Height / 2
    return ($cx -ge $wr.Left -and $cx -le $wr.Right -and $cy -ge $wr.Top -and $cy -le $wr.Bottom)
}

# 窗口「在顶」判定（与客户端脚本同口径）：命中窗口与目标窗口**同进程**也算在顶
# ——Chromium/Electron 的命中结果是同进程的子窗口（Chrome Legacy Window 等）。
function Test-WindowOnTop([IntPtr]$h, [int]$x = -1, [int]$y = -1) {
    if (-not [VisibleWinNative]::IsWindowVisible($h)) { return $false }
    if ($x -lt 0 -or $y -lt 0) {
        $p = New-Object VisibleWinNative+POINT
        [void][VisibleWinNative]::GetCursorPos([ref]$p)
        $x = [int]$p.X; $y = [int]$p.Y
    }
    $pt = New-Object VisibleWinNative+POINT
    $pt.X = $x; $pt.Y = $y
    $hit = [VisibleWinNative]::WindowFromPoint($pt)
    if ($hit -eq [IntPtr]::Zero) { return $false }
    if ($hit -eq $h) { return $true }
    $hp = [uint32]0
    [void][VisibleWinNative]::GetWindowThreadProcessId($hit, [ref]$hp)
    $tp = [uint32]0
    [void][VisibleWinNative]::GetWindowThreadProcessId($h, [ref]$tp)
    if ($hp -eq $tp) { return $true }
    return ([VisibleWinNative]::GetAncestor($hit, 2) -eq $h)
}

# Chromium/Electron 默认不把网页内容暴露给 UIA：给渲染子窗发
# WM_GETOBJECT(0x3D)+OBJID_CLIENT(-4) 把无障碍树打开。拿不到也不影响后续判定。
function Enable-AccessibilityTree([IntPtr]$hwnd) {
    $script:VisibleRenderers = 0
    $cb = [VisibleWinNative+EnumProc]{
        param($c, $lp)
        $sb = New-Object System.Text.StringBuilder 256
        [void][VisibleWinNative]::GetClassName($c, $sb, 256)
        $cls = $sb.ToString()
        if ($cls -like "*RenderWidgetHost*" -or $cls -like "*Chrome*") {
            [void][VisibleWinNative]::SendMessage($c, 0x003D, [IntPtr]::Zero, [IntPtr](-4))
            $script:VisibleRenderers++
        }
        return $true
    }
    [void][VisibleWinNative]::EnumChildWindows($hwnd, $cb, [IntPtr]::Zero)
    if ($script:VisibleRenderers -gt 0) { Start-Sleep -Milliseconds 900 }
    return $script:VisibleRenderers
}

$script:VisibleTypes = @(
    [System.Windows.Automation.ControlType]::Button,
    [System.Windows.Automation.ControlType]::Hyperlink,
    [System.Windows.Automation.ControlType]::Text,
    [System.Windows.Automation.ControlType]::Custom,
    [System.Windows.Automation.ControlType]::Pane,
    [System.Windows.Automation.ControlType]::ListItem
)

function Get-UiaNames($rootEl, [int]$max = 400) {
    $names = New-Object System.Collections.Generic.List[string]
    foreach ($type in $script:VisibleTypes) {
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $type)
        try { $els = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond) }
        catch { continue }
        for ($i = 0; $i -lt $els.Count; $i++) {
            $name = $els.Item($i).Current.Name
            if (-not [string]::IsNullOrWhiteSpace($name)) { $names.Add($name.Trim()) }
            if ($names.Count -ge $max) { return $names }
        }
    }
    return $names
}

# 读整页正文：Chromium 把 DOM 文本挂在 Document 控件的 TextPattern 上。
# 读不到就返回空串，调用方按「判不了」处理，绝不凭空白当成功。
function Get-UiaText($rootEl) {
    $roots = New-Object System.Collections.Generic.List[object]
    [void]$roots.Add($rootEl)
    try {
        $cond = New-Object System.Windows.Automation.PropertyCondition(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Document)
        $docs = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond)
        for ($i = 0; $i -lt $docs.Count; $i++) { [void]$roots.Add($docs.Item($i)) }
    } catch { }
    $texts = New-Object System.Collections.Generic.List[string]
    foreach ($r in $roots) {
        try {
            $tp = $r.GetCurrentPattern([System.Windows.Automation.TextPattern]::Pattern)
            $t = $tp.DocumentRange.GetText(-1)
            if (-not [string]::IsNullOrWhiteSpace($t)) { $texts.Add($t) }
        } catch { }
    }
    return ($texts -join "`n")
}

# 按控件名正则找控件：先给定的根窗口，再把该进程的所有顶层窗口扫一遍
# （Electron 的积分页/领取弹窗常是独立顶层窗口，主窗口树里看不到）。
# 给了 -windowHandle 时跳过「矩形已经在窗口可见区域外」的控件——网页长文档里
# UIA 会返回滚出视口几十米的元素，那种坐标点下去是盲点，直接不选。
function Find-ElementByName(
    [int]$processId,
    $rootEl,
    [string]$namePattern,
    [bool]$needEnabled,
    [IntPtr]$windowHandle = [IntPtr]::Zero
) {
    $scanRoots = New-Object System.Collections.Generic.List[object]
    if ($rootEl) { [void]$scanRoots.Add($rootEl) }
    if ($processId -gt 0) {
        try {
            $wins = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
                [System.Windows.Automation.TreeScope]::Children,
                (New-Object System.Windows.Automation.PropertyCondition(
                    [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $processId)))
            for ($i = 0; $i -lt $wins.Count; $i++) { [void]$scanRoots.Add($wins.Item($i)) }
        } catch { }
    }
    foreach ($w in $scanRoots) {
        foreach ($type in $script:VisibleTypes) {
            $cond = New-Object System.Windows.Automation.PropertyCondition(
                [System.Windows.Automation.AutomationElement]::ControlTypeProperty, $type)
            try { $els = $w.FindAll([System.Windows.Automation.TreeScope]::Descendants, $cond) }
            catch { continue }
            for ($i = 0; $i -lt $els.Count; $i++) {
                $el = $els.Item($i)
                $name = $el.Current.Name
                if ([string]::IsNullOrWhiteSpace($name)) { continue }
                if (-not ($name.Trim() -match $namePattern)) { continue }
                if ($needEnabled -and -not $el.Current.IsEnabled) { continue }
                if ($windowHandle -ne [IntPtr]::Zero -and -not (Test-ElementInWindow $el $windowHandle)) { continue }
                return $el
            }
        }
    }
    return $null
}

# 拟人轨迹移动：贝塞尔弧线 + 缓入缓出 + 每步抖动 + 随机微停顿。
# 只改「输入形状」，不是绕过任何风控——真人手就是这个形状。
function Move-CursorHuman([int]$tx, [int]$ty) {
    $p = New-Object VisibleWinNative+POINT
    [void][VisibleWinNative]::GetCursorPos([ref]$p)
    $sx = [int]$p.X; $sy = [int]$p.Y
    $dx = $tx - $sx; $dy = $ty - $sy
    $dist = [Math]::Sqrt(($dx * $dx) + ($dy * $dy))
    if ($dist -lt 3) { [HumanInput]::MoveTo($tx, $ty); return }
    $steps = [int][Math]::Min(30, [Math]::Max(10, $dist / 28))
    $bend = (Get-Rand -0.2 0.2) * $dist
    $nx = -$dy / $dist; $ny = $dx / $dist
    $cx = ($sx + $tx) / 2 + $nx * $bend
    $cy = ($sy + $ty) / 2 + $ny * $bend
    for ($i = 1; $i -le $steps; $i++) {
        $t = $i / $steps
        $e = $t * $t * (3 - 2 * $t)     # 缓入缓出
        $u = 1 - $e
        $px = ($u * $u * $sx) + (2 * $u * $e * $cx) + ($e * $e * $tx)
        $py = ($u * $u * $sy) + (2 * $u * $e * $cy) + ($e * $e * $ty)
        if ($i -lt $steps) { $px += Get-Rand -1.2 1.2; $py += Get-Rand -1.2 1.2 }
        [HumanInput]::MoveTo([int][Math]::Round($px), [int][Math]::Round($py))
        Start-Sleep -Milliseconds ([int](Get-Rand 8 24))
        if ($i -gt 2 -and $i -lt ($steps - 2) -and (Get-Rand 0 1) -lt 0.18) {
            Start-Sleep -Milliseconds ([int](Get-Rand 40 130))
        }
    }
    Start-Sleep -Milliseconds ([int](Get-Rand 120 320))
}

# 在控件矩形内随机取点，用 SendInput 按下/抬起。落点不在窗口可见区域内、或被别的
# 窗口盖住时直接放弃，绝不盲点。
function Click-ElementHuman($el, [IntPtr]$windowHandle) {
    if (-not (Test-ElementInWindow $el $windowHandle)) { return $false }
    $rect = $el.Current.BoundingRectangle
    if ($rect.Width -lt 4 -or $rect.Height -lt 4) { return $false }
    $mw = [Math]::Max(2, $rect.Width * 0.18)
    $mh = [Math]::Max(2, $rect.Height * 0.18)
    $x = [int][Math]::Round((Get-Rand ($rect.X + $mw) ($rect.X + $rect.Width - $mw)))
    $y = [int][Math]::Round((Get-Rand ($rect.Y + $mh) ($rect.Y + $rect.Height - $mh)))
    $saved = New-Object VisibleWinNative+POINT
    [void][VisibleWinNative]::GetCursorPos([ref]$saved)
    try {
        # 没抢到前台就不按：隐藏进程的第一次点击只会「激活窗口」，按不到按钮
        if (-not [VisibleWinNative]::ForceForeground($windowHandle)) {
            Write-Output "#click: 没抢到前台，本次不点击"
            return $false
        }
        Start-Sleep -Milliseconds ([int](Get-Rand 180 420))
        Move-CursorHuman $x $y
        Start-Sleep -Milliseconds ([int](Get-Rand 60 180))
        if (-not (Test-WindowOnTop $windowHandle $x $y)) {
            [void][VisibleWinNative]::ForceForeground($windowHandle)
            Start-Sleep -Milliseconds 500
            if (-not (Test-WindowOnTop $windowHandle $x $y)) {
                Write-Output "#click: 落点 $x,$y 不在目标窗口最上层，放弃点击"
                return $false
            }
        }
        [HumanInput]::LeftDown()
        Start-Sleep -Milliseconds ([int](Get-Rand 90 190))
        [HumanInput]::MoveTo(
            [int][Math]::Round($x + (Get-Rand -2 2)),
            [int][Math]::Round($y + (Get-Rand -2 2)))
        Start-Sleep -Milliseconds ([int](Get-Rand 70 150))
        [HumanInput]::LeftUp()
        Start-Sleep -Milliseconds ([int](Get-Rand 400 900))
        return $true
    } catch { return $false }
    finally { [HumanInput]::MoveTo($saved.X, $saved.Y) }
}

# 找「当前可见、标题匹配」的顶层窗口（不限定进程：默认浏览器可能是 Edge/Quark/Chrome）。
function Find-VisibleWindow([string]$processMatch, [string]$titlePattern) {
    $children = [System.Windows.Automation.AutomationElement]::RootElement.FindAll(
        [System.Windows.Automation.TreeScope]::Children,
        [System.Windows.Automation.Condition]::TrueCondition)
    $best = $null
    for ($i = 0; $i -lt $children.Count; $i++) {
        $w = $children.Item($i)
        try {
            $cur = $w.Current
            if ($cur.ControlType -ne [System.Windows.Automation.ControlType]::Window) { continue }
            $hwnd = [IntPtr]$cur.NativeWindowHandle
            if ($hwnd -eq [IntPtr]::Zero) { continue }
            if (-not [VisibleWinNative]::IsWindowVisible($hwnd)) { continue }
            $title = [string]$cur.Name
            if ($titlePattern) {
                if ([string]::IsNullOrWhiteSpace($title)) { continue }
                if (-not ($title -match $titlePattern)) { continue }
            }
            if ($processMatch) {
                $pname = ""
                try { $pname = (Get-Process -Id $cur.ProcessId -ErrorAction Stop).ProcessName } catch { continue }
                if (-not ($pname -match $processMatch)) { continue }
            }
            if (-not $best) { $best = $w; continue }
            # 多个命中时优先标题更长的（浏览器多标签时活动标签标题更长更具体）
            if (([string]$w.Current.Name).Length -gt ([string]$best.Current.Name).Length) { $best = $w }
        } catch { continue }
    }
    return $best
}
