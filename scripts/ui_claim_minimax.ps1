# MiniMax Code daily check-in via screenshot+OCR+click. ASCII code only.
# The check-in card ("每日签到 / 今天 @400") sits on the home sidebar, no navigation needed.
# On success: restores the previously focused window, and closes the client if
# this script was the one that started it (-NoClose to opt out).
param(
    [string]$OutFile = "",
    # 默认会在签到成功后关闭「本次由脚本拉起」的客户端；签到前已运行的不动。
    # -NoClose 用于探索期：保留窗口以便反复调试，不必每次重拉（重拉会弹 UAC）。
    [switch]$NoClose,
    # 方案甲（2026-10-21 拍板）：签到全程把窗口停到屏外——识别走 PrintWindow
    # （对屏外窗口有效），点击分三级：合成消息 → UIA Invoke → 移回屏内真实点击
    # （光标保存/恢复，暴露面 ~100ms）。传 -Offscreen:$false 退回旧行为。
    [bool]$Offscreen = $true
)
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "common_popup.ps1")
$logPath = "$root\logs\ps1_minimax.log"
function Log($m){ $s=(Get-Date -Format "HH:mm:ss")+" "+$m; try{[System.IO.File]::AppendAllText($logPath,$s+"`n",(New-Object System.Text.UTF8Encoding($false)))}catch{}; Write-Output $s }
function Wait-InputQuiet([int]$QuietMs = 320, [int]$MaxWaitMs = 20000) {
    # 点击前闸门：主人正在动鼠标/敲键盘时先等，停手后立刻点、点完立刻还原光标。
    # 内部 Log 一律 [void]：Log 走输出流，混进来会把返回值变成数组。
    $start = Get-Date
    $deadline = $start.AddMilliseconds($MaxWaitMs)
    $logged = $false
    while ($true) {
        $idle = [Cap32]::IdleMs()
        if ($idle -ge $QuietMs) {
            if ($logged) { [void](Log ("input-quiet: 已静默 " + $idle + "ms，开始点击（等了 " + [int]((Get-Date) - $start).TotalMilliseconds + "ms）")) }
            return $true
        }
        if (-not $logged) {
            [void](Log ("input-quiet: 用户正在操作（idle=" + $idle + "ms），等键鼠停下再点（上限 " + $MaxWaitMs + "ms）"))
            $logged = $true
        }
        if ((Get-Date) -ge $deadline) {
            [void](Log ("input-quiet: 等待 " + $MaxWaitMs + "ms 仍有键鼠输入，按最小暴露继续"))
            return $false
        }
        Start-Sleep -Milliseconds 25
    }
}
function Test-CursorAt([int]$x, [int]$y) {
    $p = [Cap32+POINT]::new()
    if (-not [Cap32]::GetCursorPos([ref]$p)) { return $false }
    return ($p.X -eq $x -and $p.Y -eq $y)
}

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# Surface terminating errors instead of dying silently.
trap {
    # 方案甲：FATAL 也不能把窗口留在屏外（A5），尽力恢复后再退出
    try { if ($script:OriginalRect) { Restore-OriginalRect } } catch { }
    # 异常路径也要收尾：只关本次拉起的 PID、把前台还给原窗口。
    try { Stop-LaunchedApp } catch { }
    try { Restore-Foreground } catch { }
    try {
        $m = "FATAL: " + $_.Exception.Message + " @ " + $_.InvocationInfo.PositionMessage
        $p = "$PSScriptRoot\..\logs\minimax_claim.json"
        [System.IO.File]::WriteAllText($p, (ConvertTo-Json -Compress @{ status = 'failed'; detail = $m }))
    } catch { }
    break
}

Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Runtime.WindowsRuntime

Add-Type @"
using System;
using System.Runtime.InteropServices;
public static class Cap32 {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  // 方案甲 BringBack-Click：点击前保存、点击后恢复物理光标（A3 日志断言用）
  [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT lpPoint);
  // 方案甲 M1/M3/M4：屏外停放 / 移回点击位 / 恢复启动 rect
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
  [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
  [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
  [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hWnd, IntPtr hdcBlt, uint nFlags);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, System.Text.StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint msg, UIntPtr wParam, IntPtr lParam, uint fuFlags, uint uTimeout, out IntPtr lpdwResult);
  [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr hWnd, ref POINT lpPoint);
  [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
  [DllImport("user32.dll")] public static extern IntPtr ChildWindowFromPointEx(IntPtr hWnd, POINT p, uint flags);
  // 2026-10-30：点击前的「静默闸门」用 GetLastInputInfo 判断主人是否在操作。
  [StructLayout(LayoutKind.Sequential)] public struct LASTINPUTINFO { public uint cbSize; public uint dwTime; }
  [DllImport("user32.dll")] public static extern bool GetLastInputInfo(ref LASTINPUTINFO plii);
  [DllImport("kernel32.dll")] public static extern uint GetTickCount();
  public static int IdleMs() {
    LASTINPUTINFO li = new LASTINPUTINFO();
    li.cbSize = (uint)Marshal.SizeOf(typeof(LASTINPUTINFO));
    if (!GetLastInputInfo(ref li)) { return 1000000; }
    uint idle = unchecked(GetTickCount() - li.dwTime);
    return idle > 1000000u ? 1000000 : (int)idle;
  }
  public struct RECT { public int Left, Top, Right, Bottom; }
  public struct POINT { public int X, Y; }
  public delegate bool EnumProc(IntPtr hWnd, IntPtr lp);
}
"@

Add-Type @"
using System;
using System.Runtime.InteropServices;
[ComImport, Guid("A5CD92FF-29BE-454C-8D04-D82879FB3F1B"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IVirtualDesktopManager {
  int IsWindowOnCurrentVirtualDesktop(IntPtr hWnd, out bool onCurrent);
}
[ComImport, Guid("AA509086-5CA9-4C25-8F95-589D3C07B48A")]
public class CVirtualDesktopManager { }
"@

$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Foundation, ContentType = WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await($WinRtOp, $ResultType) {
    $asTask = $asTaskGeneric.MakeGenericMethod($ResultType)
    $netTask = $asTask.Invoke($null, @($WinRtOp))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

# 方案甲 M1/M4 必须定义在任何调用点之前（本脚本函数是顺序生效的：
# trap/Out-Json/屏外停放都可能在文件中后部函数定义执行前触发）。
function Move-OffscreenNow {
    # M1：整窗停到主屏左界外。SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE(0x0015)——
    # 绝不激活。坐标用实测宽度动态计算（R7：多显示器/DPI 不写死）。
    if (-not $Offscreen) { return }
    if ($hwnd -eq [IntPtr]::Zero) { return }
    $cr = New-Object Cap32+RECT
    [Cap32]::GetWindowRect($hwnd, [ref]$cr) | Out-Null
    $w = $cr.Right - $cr.Left
    if ($w -le 0) { return }
    [Cap32]::SetWindowPos($hwnd, [IntPtr]::Zero, (-($w + 64)), 0, 0, 0, 0x0015) | Out-Null
}

function Restore-OriginalRect {
    # M4：关闭前把窗口移回启动 rect，防 Electron 持久化屏外位置（R1）。
    if (-not $script:OriginalRect) { return }
    if ($hwnd -eq [IntPtr]::Zero) { return }
    try {
        $r = $script:OriginalRect
        # 位置和尺寸都还原；只回位置会让被改过的尺寸永久留下。
        [Cap32]::SetWindowPos($hwnd, [IntPtr]::Zero, $r.Left, $r.Top,
            ($r.Right - $r.Left), ($r.Bottom - $r.Top), 0x0014) | Out-Null
        $chk = New-Object Cap32+RECT
        [Cap32]::GetWindowRect($hwnd, [ref]$chk) | Out-Null
        # A3 断言：关闭前 rect == 启动 rect
        Log ("restore-rect: now " + $chk.Left + "," + $chk.Top + " " + ($chk.Right-$chk.Left) + "x" + ($chk.Bottom-$chk.Top) + " (expect " + $r.Left + "," + $r.Top + " " + ($r.Right-$r.Left) + "x" + ($r.Bottom-$r.Top) + ")")
        if ($script:WasMinimized) {
            [void][Cap32]::ShowWindow($hwnd, 6)
            Log "restore-rect: minimized (was iconic)"
        }
    } catch { try { Log ("restore-rect failed: " + $_.Exception.Message) } catch { } }
}

function Test-RectOnAnyScreen($r) {
    # R1 双保险用的屏内判定：rect 与任一显示器的 bounds 相交即视为屏内
    # （多显示器左屏是负坐标，不能用 Right<0 这种朴素判断——R7）。
    try {
        Add-Type -AssemblyName System.Windows.Forms -ErrorAction SilentlyContinue
        foreach ($s in [System.Windows.Forms.Screen]::AllScreens) {
            $b = $s.Bounds
            if ($r.Right -gt $b.Left -and $r.Left -lt $b.Right -and
                $r.Bottom -gt $b.Top -and $r.Top -lt $b.Bottom) { return $true }
        }
    } catch { return $true }  # 查询失败就当在屏内，别乱动窗口
    return $false
}

$script:SavedHwnd = [IntPtr]::Zero
$script:CloseAllowed = $false

function Save-Foreground {
    # Remember what the user was actually using, so we can hand focus back.
    # If MiniMax is already in front there is nothing to restore.
    if ($script:SavedHwnd -ne [IntPtr]::Zero) { return }
    $cur = [Cap32]::GetForegroundWindow()
    if ($cur -ne [IntPtr]::Zero -and $cur -ne $hwnd) { $script:SavedHwnd = $cur }
}

function Restore-Foreground {
    if ($script:SavedHwnd -eq [IntPtr]::Zero) { return }
    # 用户已经切走并在操作时不要再抢回来（二次打断比不还原更烦）。
    if ([Cap32]::IdleMs() -lt 8000) { Log "restore-foreground: 用户正在操作，跳过抢回前台"; return }
    $h = $script:SavedHwnd
    # Windows ignores SetForegroundWindow from a process that does not own the
    # foreground. Attach to the current foreground thread first, which is the
    # sanctioned way to borrow it, then retry a couple of times.
    $myThread = [Cap32]::GetCurrentThreadId()
    $ok = $false
    for ($i = 0; $i -lt 3; $i++) {
        # SW_RESTORE first: a window on another virtual desktop is DWM-cloaked and
        # refuses to take focus until it is shown again.
        [void][Cap32]::ShowWindow($h, 9)
        Start-Sleep -Milliseconds 150
        # Tap Alt: Windows hands the foreground to whoever owns it, and a process
        # that does not will have SetForegroundWindow silently ignored otherwise.
        [Cap32]::keybd_event(0x12, 0, 0, [UIntPtr]::Zero)
        [Cap32]::keybd_event(0x12, 0, 2, [UIntPtr]::Zero)
        $scratch = [uint32]0
        $fgThread = [Cap32]::GetWindowThreadProcessId([Cap32]::GetForegroundWindow(), [ref]$scratch)
        [void][Cap32]::AttachThreadInput($myThread, $fgThread, $true)
        $ok = [Cap32]::SetForegroundWindow($h)
        [void][Cap32]::AttachThreadInput($myThread, $fgThread, $false)
        if ($ok) { break }
        Start-Sleep -Milliseconds 300
    }
    $script:SavedHwnd = [IntPtr]::Zero
}

function Stop-LaunchedApp {
    # Only ever close what *we* started. If any MiniMax process was already
    # alive when the script began, we touch nothing.
    # Default is NO-CLOSE: closing after every run forces a fresh elevated
    # launch next time, which means another UAC prompt for the human.
    if ($NoClose) { return }
    if (-not $script:CloseAllowed) { return }

    # 优先只关本次拉起的进程树：按进程名枚举会把用户中途自己打开的实例一起关掉。
    if ($script:LaunchedPid -gt 0) {
        Start-Sleep -Seconds 3
        if (-not (Get-Process -Id $script:LaunchedPid -ErrorAction SilentlyContinue)) { return }
        try { (Get-Process -Id $script:LaunchedPid -ErrorAction SilentlyContinue).CloseMainWindow() | Out-Null } catch { }
        Start-Sleep -Seconds 8
        try { taskkill /PID $script:LaunchedPid /T /F 2>$null | Out-Null } catch { }
        return
    }

    Start-Sleep -Seconds 3
    $procs = @(Get-Process -Name $AppProcess -ErrorAction SilentlyContinue)
    if ($procs.Count -eq 0) { return }

    foreach ($p in $procs) {
        try { $p.CloseMainWindow() | Out-Null } catch { }
    }
    Start-Sleep -Seconds 8
    foreach ($p in @(Get-Process -Name $AppProcess -ErrorAction SilentlyContinue)) {
        try { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } catch { }
    }
}

function Out-Json([string]$status, [string]$detail) {
    # 方案甲 M4：任何收尾之前先把窗口移回启动 rect——Electron 会把窗口位置
    # 持久化进自己的 config，留着屏外位置关闭，下次冷启动窗口还在屏外。
    if ($script:OriginalRect) { Restore-OriginalRect }
    # 运行结束一律恢复现场：关掉本次由脚本拉起的实例（签到前就开着的保留），
    # 再把前台还给运行前的窗口。失败时也不留窗口——无人值守跑完桌面不该堆着
    # 客户端，诊断信息已落日志（minimax_shot.png / ocr dump）与台账。
    Stop-LaunchedApp
    Restore-Foreground
    $payload = @{ status = $status; detail = $detail } | ConvertTo-Json -Compress
    if ($OutFile) {
        [System.IO.File]::WriteAllText($OutFile, $payload, (New-Object System.Text.UTF8Encoding($false)))
    }
    Write-Output $payload
    if ($status -eq "ok" -or $status -eq "already") { exit 0 }
    exit 2
}

$null = [Cap32]::SetProcessDPIAware()

$exe = '$env:APPDATA\AppData\Local\Programs\MiniMax Code\MiniMax Code.exe'
$AppProcess = 'MiniMax Code'

# KNOWN GAP (2026-09-23): the cold-start path below is UNVERIFIED. Launching the
# client from an automated context produced no process and no log entry at all
# (Roaming\MiniMax\logs stayed at its previous mtime), while the same context can
# launch notepad fine. So either the app or the host blocks it. If cold start
# never works, Stop-LaunchedApp can never fire -- it only closes what we started.

# Snapshot before we touch anything. If the client was ALREADY running we must
# never close it -- the user may be mid-session. Only a client we start ourselves
# is ours to shut down.
$preexisting = @(Get-Process -Name $AppProcess -ErrorAction SilentlyContinue | ForEach-Object { $_.Id })
$script:CloseAllowed = ($preexisting.Count -eq 0)
# 本次拉起的 PID：收尾只关它，避免把用户中途自己开的实例一起关掉。
$script:LaunchedPid = 0

function Test-WindowBlank($h, $w, $hh) {
    # A window can hold a perfectly good rect and still render nothing -- MiniMax
    # opens an extra all-black window next to the real one (reported by the user
    # 2026-09-30). PrintWindow a thumbnail and see whether it is one flat colour.
    try {
        $bw = [Math]::Min($w, 480)
        $bh = [Math]::Min($hh, 320)
        $b = New-Object System.Drawing.Bitmap($bw, $bh)
        $g = [System.Drawing.Graphics]::FromImage($b)
        $hdc = $g.GetHdc()
        $pw = [Cap32]::PrintWindow($h, $hdc, 2)
        $g.ReleaseHdc($hdc)
        $g.Dispose()
        if (-not $pw) { $b.Dispose(); return $true }
        $c0 = $b.GetPixel(4, 4)
        $flat = $true
        for ($i = 1; $i -le 6; $i++) {
            for ($j = 1; $j -le 6; $j++) {
                $c = $b.GetPixel([int]($bw * $i / 7), [int]($bh * $j / 7))
                if ([Math]::Abs($c.R - $c0.R) -gt 6 -or
                    [Math]::Abs($c.G - $c0.G) -gt 6 -or
                    [Math]::Abs($c.B - $c0.B) -gt 6) { $flat = $false; break }
            }
            if (-not $flat) { break }
        }
        $b.Dispose()
        return $flat
    } catch { return $true }
}

function Find-AppWindow {
    param([switch]$RequireNamed)

    $pidSet = @{}
    Get-Process 'MiniMax Code' -ErrorAction SilentlyContinue | ForEach-Object { $pidSet[[uint32]$_.Id] = $true }
    if ($pidSet.Count -eq 0) { return [IntPtr]::Zero }
    $script:Cands = @()
    $cb = [Cap32+EnumProc]{
        param($h, $lp)
        $owner = [uint32]0
        [Cap32]::GetWindowThreadProcessId($h, [ref]$owner) | Out-Null
        if ($pidSet.ContainsKey($owner)) {
            $r = New-Object Cap32+RECT
            [Cap32]::GetWindowRect($h, [ref]$r) | Out-Null
            $w = $r.Right - $r.Left
            $hh = $r.Bottom - $r.Top
            # Do NOT require IsWindowVisible here. An Electron window parked on
            # another virtual desktop (or DWM-cloaked) reports visible=false
            # while still holding a real rect -- filtering on it made us miss the
            # main window entirely and report a bogus "not found".
            if ($w -gt 500 -and $hh -gt 400) {
                $sb = New-Object System.Text.StringBuilder 256
                [Cap32]::GetWindowText($h, $sb, 256) | Out-Null
                $script:Cands += @{ h = $h; w = $w; hh = $hh; x = $r.Left; y = $r.Top;
                                    vis = [Cap32]::IsWindowVisible($h); title = $sb.ToString() }
            }
        }
        return $true
    }
    [Cap32]::EnumWindows($cb, [IntPtr]::Zero) | Out-Null

    # Every coordinate we click is derived from the chosen window's rect, so a
    # blank decoy window silently shifts the whole run. Log the candidates.
    try {
        $out = "=== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') window scan ===`n"
        foreach ($c in $script:Cands) {
            $blank = Test-WindowBlank $c.h $c.w $c.hh
            $out += ("hwnd={0} rect={1},{2} {3}x{4} visible={5} blank={6} title={7}`n" -f `
                     $c.h, $c.x, $c.y, $c.w, $c.hh, $c.vis, $blank, $c.title)
        }
        [System.IO.File]::AppendAllText(
            "$root\logs\minimax_windows.txt",
            $out, (New-Object System.Text.UTF8Encoding($false)))
    } catch { }

    # MiniMax keeps TWO top-level BrowserWindows on the SAME pid (MAIN process).
    # Cold-start timeline measured 2026-10-02, sampling every 0.3s from launch:
    #   t=0.0-0.8s  MAIN process up, zero windows
    #   t=1.3s      Chrome_WidgetWin_0 appears: 1440x756, invisible, PrintWindow
    #               returns one flat black colour   <-- decoy, exists FIRST
    #   t=2.1s      Chrome_WidgetWin_1 appears: titled "MiniMax Code", visible,
    #               renders (colour count 11 -> 35 by t=3.9s)   <-- the real one
    # The decoy is the app's promo/overlay window: on 2026-09-30 23:21-23:26 it
    # logged visible=True AND blank=False at 2880x1511 (near full-screen), which
    # is exactly the "all-black window" and "ad covering everything" the user saw.
    # Locking onto it shifts every click coordinate, which reads as "the click
    # got swallowed".
    #
    # Rank: named+visible > named > visible+renders > renders > named-but-blank.
    # An UNNAMED window that renders flat black scores 0 and is never selectable,
    # so the decoy can never win even when it is the only window present.
    $rank = @()
    foreach ($c in $script:Cands) {
        $blank = Test-WindowBlank $c.h $c.w $c.hh
        $named = $c.title -match "(?i)minimax"
        $score = 0
        if ($named -and $c.vis) { $score = 5 }
        elseif ($named) { $score = 4 }
        elseif ($c.vis -and -not $blank) { $score = 3 }
        elseif (-not $blank) { $score = 2 }
        elseif ($named) { $score = 1 }
        $rank += @{ h = $c.h; score = $score; area = ($c.w * $c.hh) }
    }
    # ⚠️ 2026-10-20：Sort-Object 的字符串属性名（'score'/'area'）对**哈希表数组**在
    # PS 5.1 下不生效——键全等退化成不稳定排序，实测输入序 [好,坏] 会选出坏窗口
    # （decoy score=0 -> Find-AppWindow 直接拒绝 -> UI 路线熄火）。必须用脚本块
    # 表达式。同款根因详见 scripts/test_username_anchor.py 背景与回归样本。
    $best = $rank | Sort-Object @{Expression={$_.score};Descending=$true}, @{Expression={$_.area};Descending=$true} |
            Select-Object -First 1
    if (-not $best) { return [IntPtr]::Zero }
    # Only the decoy around (unnamed + flat black) -> refuse, keep waiting.
    if ($best.score -le 0) { return [IntPtr]::Zero }
    # Callers waiting for a launch must demand a titled window (score>=4).
    if ($RequireNamed -and $best.score -lt 4) { return [IntPtr]::Zero }
    return $best.h
}

$hwnd = Find-AppWindow
if ($hwnd -eq [IntPtr]::Zero) {
    if (Test-Path $exe) {
        $proc = Start-Process $exe -PassThru
        if ($proc) { $script:LaunchedPid = [int]$proc.Id }
    }
    $dl = (Get-Date).AddSeconds(90)
    while ((Get-Date) -lt $dl) {
        Start-Sleep -Seconds 2
        # Require a TITLED window while waiting: the black decoy shows up first
        # and would otherwise be accepted as "the window has appeared".
        $hwnd = Find-AppWindow -RequireNamed
        if ($hwnd -ne [IntPtr]::Zero) { break }
    }
    if ($hwnd -eq [IntPtr]::Zero) {
        # Relax the titled-window rule as a last resort. Safe since 2026-10-02:
        # Find-AppWindow now scores the unnamed all-black decoy 0 and refuses it,
        # so this can no longer latch onto the decoy and click at bogus coords.
        $hwnd = Find-AppWindow
    }
    if ($hwnd -eq [IntPtr]::Zero) { Out-Json "notfound" "MiniMax Code 启动后 90s 内未出现主窗口" }
    # 冷启动后给渲染多留时间，避免抓到白屏
    Start-Sleep -Seconds 12
}

function Wait-Foreground {
    Save-Foreground
    # A window parked in the tray keeps a perfectly good rect but is NOT visible,
    # so CopyFromScreen photographs whatever sits underneath it. (Confirmed 2026-09-23:
    # IsWindowVisible=false, yet IVirtualDesktopManager says it IS on the current
    # desktop -- so this is a hidden window, not a desktop issue.) Force it back
    # on screen before trusting any screenshot or click.
    # 记住原来的最小化状态：ShowWindow(SW_RESTORE) 会把它弄没，收尾要还回去。
    # 只在第一次（还没被还原前）记录，后续 Ensure-Foreground 不能覆盖成 false。
    if ($null -eq $script:WasMinimized) { $script:WasMinimized = [Cap32]::IsIconic($hwnd) }
    [void][Cap32]::ShowWindow($hwnd, 9)
    Start-Sleep -Milliseconds 300
    if ([Cap32]::GetForegroundWindow() -eq $hwnd) { return $true }
    [Cap32]::SetForegroundWindow($hwnd) | Out-Null
    Start-Sleep -Milliseconds 800
    if ([Cap32]::GetForegroundWindow() -eq $hwnd) { return $true }
    $dl = (Get-Date).AddSeconds(45)
    while ((Get-Date) -lt $dl) {
        Start-Sleep -Milliseconds 600
        if ([Cap32]::GetForegroundWindow() -eq $hwnd) { return $true }
    }
    return $false
}

function Get-OcrLinesSafe {
    # Foreground is best-effort now: PrintWindow captures the window even when it
    # is occluded or not in front, so a refused foreground switch must not abort
    # the run (it used to return $null -> "未在前台" -> pending).
    # 屏外模式下抢前台无收益且打扰用户焦点（方案甲），直接截屏即可。
    if (-not $Offscreen) { try { Wait-Foreground | Out-Null } catch { } }
    return Get-OcrLines
}

function Test-Blank($bmp) {
    $first = $bmp.GetPixel([int]($winW / 2), [int]($winH / 2))
    for ($i = 1; $i -le 8; $i++) {
        $px = [int]($winW * $i / 9)
        for ($j = 1; $j -le 8; $j++) {
            $py = [int]($winH * $j / 9)
            $c = $bmp.GetPixel($px, $py)
            if ($c.R -ne $first.R -or $c.G -ne $first.G -or $c.B -ne $first.B) { return $false }
        }
    }
    return $true
}

# A window parked on another virtual desktop still reports a valid rect and even
# accepts SetForegroundWindow, but CopyFromScreen then captures whatever the
# CURRENT desktop shows -- we OCR a stranger's window and click into it. Refuse.
try {
    $vdm = New-Object CVirtualDesktopManager
    $onCurrent = $false
    $hr = $vdm.IsWindowOnCurrentVirtualDesktop($hwnd, [ref]$onCurrent)
    if ($hr -eq 0 -and -not $onCurrent) {
        Out-Json "pending" "MiniMax Code 在另一个虚拟桌面，无法安全截图点击（请切到它所在的桌面）"
    }
} catch { }

$rect = New-Object Cap32+RECT
[Cap32]::GetWindowRect($hwnd, [ref]$rect) | Out-Null
$winW = $rect.Right - $rect.Left
$winH = $rect.Bottom - $rect.Top
$winX = $rect.Left
$winY = $rect.Top
if ($null -eq $script:WasMinimized) { $script:WasMinimized = $false }

# --- 方案甲 M1：窗口整窗停到主屏左界外，识别全后台化 -------------------------
# 窗口仍在默认桌面（DWM 正常合成，PrintWindow 可用），只是不可见、绝不激活。
# 原 rect 存入 $script:OriginalRect，Out-Json 收尾前恢复（M4）；
# $winX/$winY 保持原位语义，供移回点击用。
$script:OriginalRect = $null
if ($Offscreen) {
    # R1 双保险：上次异常退出可能把屏外位置持久化——启动时先拨回屏内再存原 rect
    if (-not (Test-RectOnAnyScreen $rect)) {
        [Cap32]::SetWindowPos($hwnd, [IntPtr]::Zero, 100, 100, 0, 0, 0x0015) | Out-Null
        Start-Sleep -Milliseconds 300
        $rect = New-Object Cap32+RECT
        [Cap32]::GetWindowRect($hwnd, [ref]$rect) | Out-Null
        $winW = $rect.Right - $rect.Left
        $winH = $rect.Bottom - $rect.Top
        $winX = $rect.Left
        $winY = $rect.Top
        Log ("step: 检测到残留屏外位置，已拨回屏内 " + $winX + "," + $winY)
    }
    $script:OriginalRect = $rect
    Move-OffscreenNow
    Log ("step: 窗口已停到屏外（原 rect " + $winX + "," + $winY + " " + $winW + "x" + $winH + "）")
}

# 诊断用：保存一次主窗口截图，便于肉眼定位签到按钮（不影响点击逻辑）
try {
    $shot = New-Object System.Drawing.Bitmap($winW, $winH)
    $sg = [System.Drawing.Graphics]::FromImage($shot)
    $hdc2 = $sg.GetHdc()
    $pw2 = [Cap32]::PrintWindow($hwnd, $hdc2, 2)
    $sg.ReleaseHdc($hdc2)
    # 屏外坐标的 CopyFromScreen 拍到的是用户屏幕内容，屏外模式只认 PrintWindow
    if (-not $Offscreen -and (-not $pw2 -or (Test-Blank $shot))) { $sg.CopyFromScreen($winX, $winY, 0,0, $shot.Size) }
    $sg.Dispose()
    $shot.Save("$root\logs\minimax_shot.png", [System.Drawing.Imaging.ImageFormat]::Png)
    $shot.Dispose()
} catch { }

function Ocr-Bitmap($bmp) {
    $ms = New-Object System.IO.MemoryStream
    $bmp.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png)
    $stream = New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    $writer = New-Object Windows.Storage.Streams.DataWriter($stream.GetOutputStreamAt(0))
    $writer.WriteBytes($ms.ToArray())
    $ms.Dispose()
    Await ($writer.StoreAsync()) ([uint32]) | Out-Null
    Await ($writer.FlushAsync()) ([bool]) | Out-Null
    $decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $softBmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new("zh-Hans-CN"))
    if (-not $engine) { $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
    if (-not $engine) { return @() }
    $result = Await ($engine.RecognizeAsync($softBmp)) ([Windows.Media.Ocr.OcrResult])
    $lines = @()
    foreach ($line in $result.Lines) {
        $text = ($line.Text -replace "\s", "")
        if ([string]::IsNullOrWhiteSpace($text)) { continue }
        $minX = 999999; $minY = 999999; $maxX = 0; $maxY = 0
        foreach ($wd in $line.Words) {
            $r = $wd.BoundingRect
            if ($r.X -lt $minX) { $minX = [int]$r.X }
            if ($r.Y -lt $minY) { $minY = [int]$r.Y }
            if (($r.X + $r.Width) -gt $maxX) { $maxX = [int]($r.X + $r.Width) }
            if (($r.Y + $r.Height) -gt $maxY) { $maxY = [int]($r.Y + $r.Height) }
        }
        $lines += @{ text = $text; x = $minX; y = $minY; w = ($maxX - $minX); h = ($maxY - $minY) }
    }
    return ,$lines
}

function Get-OcrLines {
    # 方案甲 R2：屏外窗口受 backgroundThrottling 影响，首帧可能 2-8s 才画出
    # 内容（PoC 实测）——PrintWindow 抓到空白帧时重试（2s 间隔，上限 30s），
    # 且绝不走 CopyFromScreen 兜底：屏外坐标的屏幕捕获拍到的是用户屏幕内容。
    # 2026-10-30：上限 15→5（30s→8s）。持续空白帧多等也自愈不了，反而吃光外层预算。
    $maxTry = 1
    if ($Offscreen) { $maxTry = 5 }
    $bmp = $null
    for ($tryN = 1; $tryN -le $maxTry; $tryN++) {
        $bmp = New-Object System.Drawing.Bitmap($winW, $winH)
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        # PrintWindow captures the window itself (works while occluded / not in
        # front, and also when parked off-screen — 同一桌面，DWM 照常合成).
        $hdc = $g.GetHdc()
        $pw = [Cap32]::PrintWindow($hwnd, $hdc, 2)
        $g.ReleaseHdc($hdc)
        if ($pw -and -not (Test-Blank $bmp)) { $g.Dispose(); break }
        if (-not $Offscreen) {
            # Fall back to screen capture on a blank frame（非屏外旧行为）.
            $g.CopyFromScreen($winX, $winY, 0, 0, $bmp.Size)
            $g.Dispose()
            break
        }
        $g.Dispose()
        if ($tryN -lt $maxTry) {
            if ($tryN -eq 1) { Log "step: 屏外捕获空白帧，2s 间隔重试（backgroundThrottling 容忍）" }
            $bmp.Dispose()
            Start-Sleep -Seconds 2
        }
    }
    $lines1 = Ocr-Bitmap $bmp
    if ($lines1.Count -ge 3) {
        try { $script:ShotBmp = $bmp.Clone() } catch { }
        $bmp.Dispose()
        return ,$lines1
    }
    if ($Offscreen) {
        # 屏外没有 CopyFromScreen 兜底可用（拍到的是用户屏幕）；Electron 偶发
        # 交出陈旧未渲染表面（OCR 行数极少）——同一 PrintWindow 短重试替代。
        for ($k = 0; $k -lt 2; $k++) {
            Start-Sleep -Seconds 2
            $bmp.Dispose()
            $bmp = New-Object System.Drawing.Bitmap($winW, $winH)
            $g = [System.Drawing.Graphics]::FromImage($bmp)
            $hdc = $g.GetHdc()
            [Cap32]::PrintWindow($hwnd, $hdc, 2) | Out-Null
            $g.ReleaseHdc($hdc)
            $g.Dispose()
            $lines1 = Ocr-Bitmap $bmp
            if ($lines1.Count -ge 3) { break }
        }
        try { $script:ShotBmp = $bmp.Clone() } catch { }
        $bmp.Dispose()
        return ,$lines1
    }

    $bmp2 = New-Object System.Drawing.Bitmap($winW, $winH)
    $g2 = [System.Drawing.Graphics]::FromImage($bmp2)
    $g2.CopyFromScreen($winX, $winY, 0, 0, $bmp2.Size)
    $g2.Dispose()
    $lines2 = Ocr-Bitmap $bmp2
    if ($lines2.Count -gt $lines1.Count) {
        try { $script:ShotBmp = $bmp2.Clone() } catch { }
        $bmp.Dispose()
        $bmp2.Dispose()
        return ,$lines2
    }
    $bmp2.Dispose()
    try { $script:ShotBmp = $bmp.Clone() } catch { }
    $bmp.Dispose()
    return ,$lines1
}

function Find-Line($lines, [string]$needle) {
    foreach ($l in $lines) {
        if ($l.text.Contains($needle)) { return $l }
    }
    return $null
}

# --- 方案甲：屏外点击的三级机制（M1/M4 的定义在文件头部，调用点更早） --------

function Send-SynthMouse([int]$ax, [int]$ay, [switch]$HoverOnly) {
    # 合成鼠标消息（WM_MOUSEMOVE/WM_LBUTTONDOWN/UP）送到窗口消息队列。
    # 与窗口屏幕位置无关：客户区相对坐标在屏外同样有效（方案甲第一级，
    # 零屏幕暴露）。坐标一律按窗口**当前**位置换算：非屏外模式等同于原逻辑。
    $cr = New-Object Cap32+RECT
    [Cap32]::GetWindowRect($hwnd, [ref]$cr) | Out-Null
    $sx = $cr.Left + $ax
    $sy = $cr.Top + $ay

    # Prefer the real top-most window at the point (Electron/CEF popups may be
    # separate windows), verifying the process.（屏外时 WindowFromPoint 命中
    # 不到任何窗口，target 自然落回主窗口。）
    $sp = [Cap32+POINT]::new()
    $sp.X = $sx
    $sp.Y = $sy
    $top = [Cap32]::WindowFromPoint($sp)
    $target = $hwnd
    if ($top -ne [IntPtr]::Zero) {
        $pidTop = [uint32]0
        [Cap32]::GetWindowThreadProcessId($top, [ref]$pidTop) | Out-Null
        $pidMain = [uint32]0
        [Cap32]::GetWindowThreadProcessId($hwnd, [ref]$pidMain) | Out-Null
        if ($pidTop -eq $pidMain) { $target = $top }
    }
    $cp = [Cap32+POINT]::new()
    $cp.X = $sx
    $cp.Y = $sy
    [Cap32]::ScreenToClient($target, [ref]$cp) | Out-Null
    for ($k = 0; $k -lt 4; $k++) {
        $c = [Cap32]::ChildWindowFromPointEx($target, $cp, 1)
        if ($c -eq [IntPtr]::Zero -or $c -eq $target) { break }
        $target = $c
        $cp.X = $sx
        $cp.Y = $sy
        [Cap32]::ScreenToClient($target, [ref]$cp) | Out-Null
    }
    $lp = [IntPtr]((($cp.Y -band 0xFFFF) * 65536) -bor ($cp.X -band 0xFFFF))
    $res = [IntPtr]::Zero
    # hover first: some buttons only render on hover
    [Cap32]::SendMessageTimeout($target, 0x0200, [UIntPtr]::Zero, $lp, 0, 1000, [ref]$res) | Out-Null
    $script:LastSynthTarget = $target
    if ($HoverOnly) { return $true }
    Start-Sleep -Milliseconds 150
    $r1 = [Cap32]::SendMessageTimeout($target, 0x0201, [UIntPtr]::new([uint64]1), $lp, 0, 1500, [ref]$res)
    Start-Sleep -Milliseconds 90
    $r2 = [Cap32]::SendMessageTimeout($target, 0x0202, [UIntPtr]::Zero, $lp, 0, 1500, [ref]$res)
    return ($r1 -ne [IntPtr]::Zero -and $r2 -ne [IntPtr]::Zero)
}

function Send-SynthEsc {
    # ESC 的屏外等价物：keybd_event 会落到用户的前台窗口，绝不能发；
    # WM_KEYDOWN/UP 直投客户端消息队列，与位置无关。
    $res = [IntPtr]::Zero
    [Cap32]::SendMessageTimeout($hwnd, 0x0100, [UIntPtr]::new([uint64]0x1B), [IntPtr]::Zero, 0, 1000, [ref]$res) | Out-Null
    Start-Sleep -Milliseconds 60
    [Cap32]::SendMessageTimeout($hwnd, 0x0101, [UIntPtr]::new([uint64]0x1B), [IntPtr]::Zero, 0, 1000, [ref]$res) | Out-Null
}

function Invoke-AtPoint([int]$ax, [int]$ay) {
    # 方案甲 M2（第二级）：UIA InvokePattern。COM 与窗口位置无关，屏外也能
    # Invoke。找 BoundingRectangle 包含目标点且支持 Invoke 的最小元素。
    # 任何异常都视为「找不到」——调用方继续走 BringBack-Click（R5：Invoke
    # 后是否真点中，由原有点击后判据 OCR 复核裁定，这里不做任何重试）。
    try {
        Add-Type -AssemblyName UIAutomationClient -ErrorAction SilentlyContinue
        Add-Type -AssemblyName UIAutomationTypes -ErrorAction SilentlyContinue
        $cr = New-Object Cap32+RECT
        [Cap32]::GetWindowRect($hwnd, [ref]$cr) | Out-Null
        $px = $cr.Left + $ax
        $py = $cr.Top + $ay
        $rootEl = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
        if (-not $rootEl) { return $false }
        $walker = [System.Windows.Automation.TreeWalker]::RawViewWalker
        $best = $null
        $bestArea = [double]::MaxValue
        $budget = 2000
        $stack = New-Object System.Collections.Stack
        $stack.Push($rootEl)
        while ($stack.Count -gt 0 -and $budget -gt 0) {
            $el = $stack.Pop()
            $budget--
            if (-not $el) { continue }
            try {
                $rc = $el.Current.BoundingRectangle
                if ($rc.Width -le 0 -or $rc.Height -le 0) { continue }
                if ($px -lt $rc.Left -or $px -ge $rc.Right -or $py -lt $rc.Top -or $py -ge $rc.Bottom) { continue }
                $area = $rc.Width * $rc.Height
                $pat = $null
                if ($area -lt $bestArea -and $el.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat)) {
                    $best = $el
                    $bestArea = $area
                }
                $kid = $walker.GetFirstChild($el)
                while ($kid -and $budget -gt 0) {
                    $stack.Push($kid)
                    $kid = $walker.GetNextSibling($kid)
                }
            } catch { }
        }
        if (-not $best) { Log ("uia: no invokable element @ " + $ax + "," + $ay); return $false }
        $pat2 = $null
        if (-not $best.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$pat2)) { return $false }
        ([System.Windows.Automation.InvokePattern]$pat2).Invoke()
        Log ("uia: invoked '" + $best.Current.Name + "' @ " + $ax + "," + $ay)
        return $true
    } catch {
        Log ("uia: " + $_.Exception.Message)
        return $false
    }
}

function Test-ClickVisible([int]$cx, [int]$cy) {
    # 项目铁律 4 反遮挡（R3）：点击点上最顶层的窗口必须属于客户端进程，
    # 否则真实点击会落到别人的窗口上。
    $sp = [Cap32+POINT]::new()
    $sp.X = $cx
    $sp.Y = $cy
    $top = [Cap32]::WindowFromPoint($sp)
    if ($top -eq [IntPtr]::Zero) { return $false }
    $pidTop = [uint32]0
    [Cap32]::GetWindowThreadProcessId($top, [ref]$pidTop) | Out-Null
    $pidMain = [uint32]0
    [Cap32]::GetWindowThreadProcessId($hwnd, [ref]$pidMain) | Out-Null
    return ($pidTop -eq $pidMain)
}

function BringBack-Click([int]$ax, [int]$ay) {
    # 方案甲 M3（第三级）：窗口移回点击位 → 保存光标 → 真实点击 → 恢复光标
    # → 移回屏外。点击位默认原位，被遮挡则试 (0,0)，再不行放弃（pending 由
    # 后继判据裁定，不重试——SAFETY 第 3 条）。
    $spots = @(@($winX, $winY), @(0, 0))
    $placed = $false
    $cx = 0
    $cy = 0
    foreach ($s in $spots) {
        [Cap32]::SetWindowPos($hwnd, [IntPtr]::Zero, $s[0], $s[1], 0, 0, 0x0015) | Out-Null
        Start-Sleep -Milliseconds 300
        $cx = $s[0] + $ax
        $cy = $s[1] + $ay
        if (Test-ClickVisible $cx $cy) { $placed = $true; break }
        Log ("bringback: spot " + $s[0] + "," + $s[1] + " 被遮挡")
    }
    if (-not $placed) {
        Log "bringback: 两个点击位都被遮挡，跳过真实点击"
        Move-OffscreenNow
        return
    }
    # 2026-10-30：等主人停手再点；hover 的 120ms 里光标被挪走就不盲点，重试一次。
    # 2026-11-11：等到超时仍活跃就放弃，不再硬点。
    if (-not (Wait-InputQuiet 320 20000)) {
        Log "bringback: 用户持续操作，放弃本次真实点击"
        Move-OffscreenNow
        return
    }
    # 等待期间点击位可能被新窗口盖住：点前再验一次。
    if (-not (Test-ClickVisible $cx $cy)) {
        Log "bringback: 等待期间点击位被遮挡，放弃本次真实点击"
        Move-OffscreenNow
        return
    }
    $saved = [Cap32+POINT]::new()
    [Cap32]::GetCursorPos([ref]$saved) | Out-Null
    $clicked = $false
    try {
        for ($attempt = 1; $attempt -le 2 -and -not $clicked; $attempt++) {
            if ($attempt -gt 1) { [void](Wait-InputQuiet 320 20000) }
            [Cap32]::SetCursorPos($cx, $cy) | Out-Null
            Start-Sleep -Milliseconds 120
            if (-not (Test-CursorAt $cx $cy)) {
                [void](Log ("bringback: 光标被挪走（attempt " + $attempt + "），不盲点"))
                continue
            }
            [Cap32]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
            [Cap32]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
            $clicked = $true
        }
        [Cap32]::SetCursorPos($saved.X, $saved.Y) | Out-Null
        if ($clicked) {
            [void](Log ("bringback: real click @ " + $cx + "," + $cy + " (cursor saved " + $saved.X + "," + $saved.Y + ")"))
        } else {
            [void](Log ("bringback: 光标两次都被挪走，放弃本次点击 @ " + $cx + "," + $cy))
        }
    } finally {
        # R4：任何异常路径都要恢复光标并重新停到屏外
        [Cap32]::SetCursorPos($saved.X, $saved.Y) | Out-Null
        $now = [Cap32+POINT]::new()
        [Cap32]::GetCursorPos([ref]$now) | Out-Null
        # A3 断言：点击前后 GetCursorPos 一致
        Log ("bringback: cursor restored " + $now.X + "," + $now.Y + " (expect " + $saved.X + "," + $saved.Y + ")")
        Move-OffscreenNow
    }
}

function Click-At([int]$ax, [int]$ay, [switch]$SkipSynth, [switch]$SkipUia) {
    $cr = New-Object Cap32+RECT
    [Cap32]::GetWindowRect($hwnd, [ref]$cr) | Out-Null
    $sx = $cr.Left + $ax
    $sy = $cr.Top + $ay

    # 1) Already in front -> real input injection (most reliable).
    #    （屏外模式不走这条：窗口永不抢前台，且屏外坐标不能直接真实点击。）
    if (-not $Offscreen -and [Cap32]::GetForegroundWindow() -eq $hwnd) {
        [Cap32]::SetCursorPos($sx, $sy) | Out-Null
        Start-Sleep -Milliseconds 120
        [Cap32]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
        [Cap32]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
        return
    }

    # 2) Otherwise deliver the click into the window's own message queue.
    #    屏外模式下这是第一级（与位置无关，零暴露）；对真正的动作按钮无效是
    #    已知事实，调用方对那类点击传 -SkipSynth 直接走 UIA → 移回真实点击。
    if (-not $SkipSynth) {
        $msgOk = Send-SynthMouse $ax $ay
        $mode = 'msg-fail'
        if ($msgOk) { $mode = 'msg-ok' }
        try {
            $line = "$(Get-Date -Format HH:mm:ss) mode=$mode target=$($script:LastSynthTarget) ax=$ax ay=$ay win=" + $winW + "x" + $winH + "`n"
            [System.IO.File]::AppendAllText("$PSScriptRoot\..\logs\_clickmode.txt", $line)
        } catch { }
        if ($msgOk) { return }
    }

    if ($Offscreen) {
        # 3) UIA InvokePattern（与位置无关）；4) 移回屏内一次真实点击。
        #    -SkipUia：MiniMax 前端过滤 isTrusted=false 的 InvokePattern
        #    （见 agent_credit/ui_claim.py 注释），调用方可跳过这一级。
        if (-not $SkipUia) {
            # Log 走输出流：失败时返回「日志+$false」非空数组会被判真（2026-10-22 实锤）
            $uiaOut = @(Invoke-AtPoint $ax $ay)
            if ($uiaOut -contains $true) { return }
        }
        BringBack-Click $ax $ay
        return
    }

    # 3) Last resort: real cursor input anyway（非屏外旧行为）.
    [Cap32]::SetCursorPos($sx, $sy) | Out-Null
    Start-Sleep -Milliseconds 120
    [Cap32]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
    [Cap32]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
}

$lines = Get-OcrLinesSafe
Log "step: OCR 首页截图"
if ($null -eq $lines) { Out-Json "pending" "MiniMax Code 未在前台（请点击其窗口后重试）" }

# Sanity gate: confirm we actually photographed MiniMax. A top-most window parked
# over it (or another desktop) still yields a plausible-looking OCR dump -- and we
# would then click straight into that stranger's window. Its title bar sits at the
# very top, so require the brand string up there before touching the mouse.
$confirmed = $false
$confirmTries = 0
while (-not $confirmed -and $confirmTries -lt 4) {
    $confirmTries++
    foreach ($l in $lines) {
        if ($l.y -lt 120 -and $l.text -match "(?i)min[i1l]max|code") { $confirmed = $true; break }
    }
    # 容错：只要捕捉到 MiniMax 主页特有的「每日签到」卡片即确认窗口正确
    # （OCR 偶发把标题栏误识为 MinlMaxC0de，品牌串匹配会漏，改用语义特征词）
    if (-not $confirmed) {
        foreach ($l in $lines) {
            if ($l.text -match "每日签到") { $confirmed = $true; break }
        }
    }
    if ($confirmed) { break }
    # Cold start often lands on a white/black unrendered frame (confirmed
    # 2026-09-30: fresh launch -> blank bitmap -> zero OCR lines -> instant
    # pending). Wait for the renderer to catch up, then re-shoot.
    Start-Sleep -Seconds 6
    $lines = Get-OcrLinesSafe
    if ($null -eq $lines) { break }
}
if (-not $confirmed) {
    $top = ($lines | Where-Object { $_.y -lt 120 } | Select-Object -First 5 | ForEach-Object { $_.text }) -join "/"
    Out-Json "pending" ("截图未确认是 MiniMax 窗口（顶部无标题，可能被遮挡），已放弃点击。顶部: " + $top)
}

Log "step: 窗口已确认是 MiniMax，开始找签到卡"
# --- Ad interstitial handling (2026-09-30) ---
# The client pops a full-window promo ("模型上新/双重福利，限时开启", active
# 2026-09-28..10-07). Its copy contains BOTH "每日签到" and "领取", which hijacked
# the anchor+button search and clicked into the ad text (614,658 = ad body).
# Detect the ad, try ESC to dismiss, re-shoot; if it survives, fail safe
# (pending, no click) instead of poking a stranger's pixels.
function Test-AdPresent($ls) {
    if (Find-PopupMarker $ls) { return $true }
    foreach ($l in $ls) {
        if ($l.text -match "双重福利|福利一|福利二|立即体验|国庆|首发上线") { return $true }
    }
    return $false
}

# Diagnostic only: when ESC cannot dismiss the ad we need to know WHERE its close
# affordance lives. Dump the OCR geometry, the UIA element tree and a dark-pixel
# scan of the ad's top band so the next iteration can click with evidence instead
# of guessing.
function Write-AdProbe($ls) {
    $out = "=== $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ad probe ===`n"
    $out += "window: ${winW}x${winH} at ${winX},${winY} hwnd=$hwnd`n"
    $out += "--- OCR ---`n"
    foreach ($l in $ls) { $out += ("{0} | {1},{2} {3}x{4}`n" -f $l.text, $l.x, $l.y, $l.w, $l.h) }
    try {
        Add-Type -AssemblyName UIAutomationClient
        Add-Type -AssemblyName UIAutomationTypes
        $ae = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
        $all = $ae.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                           [System.Windows.Automation.Condition]::TrueCondition)
        $out += "--- UIA count: " + $all.Count + " ---`n"
        $n = 0
        foreach ($e in $all) {
            if ($n++ -gt 400) { break }
            try {
                $nm = $e.Current.Name
                $ct = $e.Current.ControlType.ProgrammaticName
                if (-not $nm -and $ct -notmatch 'Button|Hyperlink|Image') { continue }
                $r = $e.Current.BoundingRectangle
                $out += ("{0} | {1} | {2},{3} {4}x{5}`n" -f $ct, $nm,
                         [int]$r.X, [int]$r.Y, [int]$r.Width, [int]$r.Height)
            } catch { }
        }
    } catch { $out += "UIA failed: " + $_.Exception.Message + "`n" }
    # Dark-pixel scan: the promo's close glyph is usually a small dark mark near
    # the top-right of the ad panel. Report dark pixel clusters in the top band.
    try {
        if ($script:ShotBmp) {
            $bmp = $script:ShotBmp
            $out += "--- dark clusters (top band y<260) ---`n"
            $sw = $bmp.Width
            $sh = [Math]::Min($bmp.Height, 260)
            $grid = @{}
            for ($y = 0; $y -lt $sh; $y += 4) {
                for ($x = 0; $x -lt $sw; $x += 4) {
                    $c = $bmp.GetPixel($x, $y)
                    if ($c.R -lt 90 -and $c.G -lt 90 -and $c.B -lt 90) {
                        $key = "{0},{1}" -f ([int]($x / 40)), ([int]($y / 40))
                        if (-not $grid.ContainsKey($key)) { $grid[$key] = 0 }
                        $grid[$key] = $grid[$key] + 1
                    }
                }
            }
            foreach ($k in ($grid.GetEnumerator() | Sort-Object -Property Value -Descending | Select-Object -First 12)) {
                $out += ("cell {0} dark={1}`n" -f $k.Key, $k.Value)
            }
        }
    } catch { $out += "pixel scan failed: " + $_.Exception.Message + "`n" }
    [System.IO.File]::AppendAllText(
        "$root\logs\minimax_ad_probe.txt",
        $out, (New-Object System.Text.UTF8Encoding($false)))
}


# Anchor: the "每日签到" card, which lives in the far-LEFT sidebar.
# A plain text search happily matches the same phrase inside a chat transcript
# (this project's own conversations contain it), which sent us clicking into the
# chat column. Take the leftmost hit and reject anything in the right-hand column.
#
# 2026-09-30: the promo panel ("双重福利，限时开启", 9/28-10/07) is NORMAL CONTENT,
# not a modal -- it sits in the right-hand content column (x>=649) and its copy
# contains both "每日签到" and "领取". It does NOT cover the sidebar card
# (verified: card at x=54/1306, button at x=273/1605). So: never try to dismiss
# it (ESC cannot, and refusing to run blocks a perfectly good claim) -- instead
# confine the search to the left sidebar, which is <600px wide at any window size.
function Find-Anchor($ls) {
    $best = $null
    foreach ($l in $ls) {
        # Length cap: the ad copy "…登录MiniMaxCode并完成每日签到，即" is a long
        # sentence that happens to CONTAIN the phrase; the real card label is 4 chars.
        if ($l.text.Contains("每日签到") -and $l.text.Length -le 12 -and $l.x -lt 600) {
            if ($null -eq $best -or $l.x -lt $best.x) { $best = $l }
        }
    }
    return $best
}

$anchor = Find-Anchor $lines

# The promo is usually harmless furniture in the right-hand column -- but it also
# ships as a translucent modal: OCR still reads the sidebar through it, yet every
# click is swallowed by the overlay (verified 2026-09-30: three post-click frames
# identical, button text never changed). ESC does not dismiss it, so aim at the
# close glyph near the top-right of the ad panel, then verify the panel is gone
# before trusting any further click.
function Dismiss-AdModal($ls) {
    # 2027-01-01：共享弹窗规则优先（强标记 + 明确关闭控件），命中即点并复核；
    # 失败再退回原有广告卡右上角像素候选。
    $hit = Find-PopupOverlay $ls $winW $winH
    if ($hit -and $hit.Close) {
        $cx = [int]$hit.Close.x + [int]($hit.Close.w / 2)
        $cy = [int]$hit.Close.y + [int]($hit.Close.h / 2)
        Log ("popup-overlay: click shared close '" + $hit.Kind + "' @" + $cx + "," + $cy)
        Click-At $cx $cy
        Start-Sleep -Milliseconds 1300
        $after = Get-OcrLinesSafe
        if ($null -ne $after -and -not (Test-AdPresent $after)) { $script:lines = $after; return $true }
    }
    $minX = 999999; $minY = 999999; $maxX = 0; $maxY = 0
    foreach ($l in $ls) {
        if ($l.text -match "双重福利|福利一|福利二|首发上线|立即体验|国庆") {
            if ($l.x -lt $minX) { $minX = $l.x }
            if ($l.y -lt $minY) { $minY = $l.y }
            if (($l.x + $l.w) -gt $maxX) { $maxX = $l.x + $l.w }
            if (($l.y + $l.h) -gt $maxY) { $maxY = $l.y + $l.h }
        }
    }
    if ($maxX -eq 0) { return $false }
    $cands = @(
        @{ x = $maxX + 28; y = $minY - 8 },
        @{ x = $maxX + 28; y = $minY + 16 },
        @{ x = $maxX - 12; y = $minY - 28 },
        @{ x = $maxX + 56; y = $minY + 24 },
        @{ x = $maxX - 44; y = $minY - 18 }
    )
    foreach ($c in $cands) {
        if ($c.x -ge ($winW - 40) -or $c.y -lt 40) { continue }
        Click-At ([int]$c.x) ([int]$c.y)
        Start-Sleep -Milliseconds 1300
        $after = Get-OcrLinesSafe
        if ($null -eq $after) { continue }
        if (-not (Test-AdPresent $after)) { $script:lines = $after; return $true }
    }
    return $false
}

if ((Test-AdPresent $lines)) {
    $null = Dismiss-AdModal $lines
    $anchor = Find-Anchor $lines
}
if (-not $anchor -and (Test-AdPresent $lines)) {
    # Sometimes the same promo DOES come up as a full-window interstitial that
    # hides the sidebar entirely (seen 00:03 on the same day). ESC is the only
    # safe dismissal we have; if the sidebar comes back we carry on, otherwise
    # we stop instead of clicking blind.
    for ($k = 0; $k -lt 2 -and -not $anchor; $k++) {
        # ESC 收全屏插页（屏外：keybd_event 会落到用户前台窗口，改投客户端队列）
        if ($Offscreen) {
            Send-SynthEsc
        } else {
            [Cap32]::keybd_event(0x1B, 0, 0, [UIntPtr]::Zero)
            Start-Sleep -Milliseconds 80
            [Cap32]::keybd_event(0x1B, 0, 2, [UIntPtr]::Zero)   # KEYEVENTF_KEYUP
        }
        Start-Sleep -Milliseconds 1500
        $after = Get-OcrLinesSafe
        if ($null -eq $after) { break }
        $lines = $after
        $anchor = Find-Anchor $lines
    }
}
if (-not $anchor) {
    # OCR can simply miss one frame -- re-shoot before concluding anything.
    for ($k = 0; $k -lt 2 -and -not $anchor; $k++) {
        Start-Sleep -Seconds 3
        $again = Get-OcrLinesSafe
        if ($null -eq $again) { break }
        $lines = $again
        $anchor = Find-Anchor $lines
    }
}
if (-not $anchor) {
    # A rendered sidebar with NO check-in card means the card has collapsed --
    # that only happens after today's claim went through (verified 2026-09-30
    # 23:21: sidebar read fine, card gone, account already claimed). Reporting
    # that as "pending" made a perfectly good day look like a failure.
    $sidebar = $false
    foreach ($l in $lines) {
        if ($l.x -lt 600 -and $l.text -match "新建|插件|定时|网站|远程|本地|项目") { $sidebar = $true; break }
    }
    if ($sidebar) {
        Out-Json "already" "签到卡已收起（侧栏正常渲染），判定今日已签"
    }
    Write-AdProbe $lines
    $peek = ($lines | Select-Object -First 8 | ForEach-Object { $_.text }) -join "/"
    Out-Json "pending" ("未找到「每日签到」卡片（今日已签后卡片会收起），当前页面: " + $peek)
}

# Already-checked markers on/near the card.
# NOTE: the action button ("签到得@400") sits ~370px BELOW the "每日签到" title,
# so the window must extend far down from the anchor, not +/-120.
foreach ($l in $lines) {
    if (($l.text.Contains("已签") -or $l.text.Contains("已领")) -and
        $l.y -ge ($anchor.y - 60) -and $l.y -le ($anchor.y + 700) -and $l.x -lt ($anchor.x + 500)) {
        Out-Json "already" ("今日已签（" + $l.text + "）")
    }
}

# Button: prefer the real action button ("签到得@400"), fall back to the "今天" cell.
# Clicking the "今天" label was the historical bug -- it is not clickable.
$btn = $null
foreach ($l in $lines) {
    if ($l.y -le $anchor.y) { continue }
    if ($l.y -gt ($anchor.y + 700)) { continue }
    if ($l.x -gt ($anchor.x + 400)) { continue }
    if ($l.text -match "连续签到") { continue }
    # Length cap: ad body "可领取双倍免费积分，新老用户均可参与…" (25+ chars) used
    # to match "领取"; the real button is "签到得@400"-shaped, well under 16.
    if ($l.text.Length -gt 16) { continue }
    if ($l.text -match "签到得|领取|领积分|签到领") {
        if ($null -eq $btn -or $l.y -gt $btn.y) { $btn = $l }
    }
}
if (-not $btn) {
    # Once today's claim goes through the card collapses: the title stays but the
    # day grid and the button are gone. Clicking anything here is pointless, so
    # read that shape as "already claimed" instead of firing a blind click.
    $hasGrid = $false
    foreach ($l in $lines) {
        if ($l.y -le $anchor.y) { continue }
        if ($l.y -gt ($anchor.y + 700)) { continue }
        if ($l.x -gt ($anchor.x + 500)) { continue }
        if ($l.text -match "天|@|签到得|领取") { $hasGrid = $true; break }
    }
    if (-not $hasGrid) {
        Out-Json "already" "签到卡只剩标题（日期格与按钮均已收起），判定今日已签"
    }
    # Geometric fallback: the action button sits at a FIXED offset from the
    # "每日签到" title -- measured (+207, +373) across two different window sizes.
    $btn = @{ text = "(fallback-offset)"; x = ($anchor.x + 114); y = ($anchor.y + 360); w = 185; h = 26 }
}
$btnX = $btn.x + [int]($btn.w / 2)
$btnY = $btn.y + [int]($btn.h / 2)

if ($OutFile -eq "__DUMP__") { }

# Dump for offline tuning
$dumpPath = "$root\logs\minimax_ocr_dump.txt"
try {
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $lines_txt = ($lines | ForEach-Object { "{0} | {1},{2} {3}x{4}" -f $_.text, $_.x, $_.y, $_.w, $_.h }) -join "`n"
    [System.IO.File]::AppendAllText($dumpPath, "[$stamp]`n$lines_txt`n---`n", (New-Object System.Text.UTF8Encoding($false)))
} catch { }

Log ("step: 点击签到按钮 " + $btn.text + " @ " + $btnX + "," + $btnY)
# -SkipSynth：合成消息对真正动作按钮无效是实证事实；-SkipUia：MiniMax 前端
# 过滤 isTrusted=false 的 InvokePattern（见 ui_claim.py 注释）——直接移回真实点击。
Click-At $btnX $btnY -SkipSynth -SkipUia

# Multi-frame verification: button text change / success toast / already marker.
$okHit = $null
$alreadyHit = $null
foreach ($wait in @(1500, 2500, 3500)) {
    Start-Sleep -Milliseconds $wait
    $after = Get-OcrLinesSafe
    if ($null -eq $after) { continue }
    # Post-click frames were never recorded, so a "no success toast" result was
    # undebuggable: we could not tell a missed click from a missed marker.
    try {
        $atxt = ($after | ForEach-Object { "{0} | {1},{2} {3}x{4}" -f $_.text, $_.x, $_.y, $_.w, $_.h }) -join "`n"
        [System.IO.File]::AppendAllText(
            "$root\logs\minimax_after_dump.txt",
            "[wait=$wait btnY=$btnY]`n$atxt`n---`n", (New-Object System.Text.UTF8Encoding($false)))
    } catch { }
    Log ("step: 点击后复核 wait=" + $wait + "ms")
    $a2 = Find-Line $after "每日签到"
    if (-not $a2) { continue }
    foreach ($l in $after) {
        if (($l.text.Contains("成功") -or $l.text.Contains("已领") -or $l.text.Contains("已签")) -and
            [Math]::Abs($l.y - $btnY) -lt 300 -and $l.x -lt ($a2.x + 600)) {
            if ($l.text -notmatch "连续签到得") { $okHit = $l; break }
        }
    }
    if ($okHit) { break }
    foreach ($l in $after) {
        if ($l.text.Contains("已签") -and [Math]::Abs($l.y - $btnY) -lt 300 -and $l.x -lt ($a2.x + 500)) {
            $alreadyHit = $l; break
        }
    }
    if ($alreadyHit) { break }
}
if ($okHit) { Out-Json "ok" ("签到成功: " + $okHit.text) }
if ($alreadyHit) { Out-Json "already" ("点击后显示: " + $alreadyHit.text) }
Out-Json "pending" ("已点击签到按钮「" + $btn.text + "」@ " + $btnX + "," + $btnY + "，未检测到成功提示")
