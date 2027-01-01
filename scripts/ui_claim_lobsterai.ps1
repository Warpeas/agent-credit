# LobsterAI daily check-in: -Explore (layout only, no click) / default (claim).
# ASCII code only. Same pattern as MiniMax: runas-elevated launch, wait for the
# WINDOW (not just the process), poll until the loading screen is gone, OCR, click.
param(
    [switch]$Explore,
    [switch]$Verify,
    # Phase separation: with -NoLaunch this script NEVER starts the app; it only
    # operates on an already-running window (fails fast with notfound otherwise).
    # Lets recognize/claim/verify run repeatedly without re-launching.
    [switch]$NoLaunch,
    [string]$OutFile = "",
    # 方案甲（2026-10-21 拍板）：签到全程把窗口停到屏外——识别走 PrintWindow
    # （对屏外窗口有效），点击分三级：合成消息 → UIA Invoke → 移回屏内真实点击
    # （光标保存/恢复，暴露面 ~100ms）。传 -Offscreen:$false 退回旧行为。
    [bool]$Offscreen = $true
)
$root = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot "common_popup.ps1")
$ErrorActionPreference = "Stop"
$logPath = "$root\logs\_lobsterai_log.txt"
function Log($m){ $s=(Get-Date -Format "HH:mm:ss")+" "+$m; try{[System.IO.File]::AppendAllText($logPath,$s+"`n",(New-Object System.Text.UTF8Encoding($false)))}catch{}; Write-Output $s }
function Wait-InputQuiet([int]$QuietMs = 320, [int]$MaxWaitMs = 20000) {
    # 点击前闸门：主人正在动鼠标/敲键盘时先等，停手后立刻点、点完立刻还原光标。
    # 内部 Log 一律 [void]：Log 走输出流，混进来会把返回值变成数组。
    $start = Get-Date
    $deadline = $start.AddMilliseconds($MaxWaitMs)
    $logged = $false
    while ($true) {
        $idle = [L32]::IdleMs()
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
    $p = [L32+POINT]::new()
    if (-not [L32]::GetCursorPos([ref]$p)) { return $false }
    return ($p.X -eq $x -and $p.Y -eq $y)
}
try {
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Runtime.WindowsRuntime
Add-Type @"
using System; using System.Runtime.InteropServices; using System.Text;
public static class L32 {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
  [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
  [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
  [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int n);
  [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr hAfter, int x, int y, int cx, int cy, uint flags);
  [DllImport("user32.dll")] public static extern int GetSystemMetrics(int n);
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
  // 方案甲 BringBack-Click：点击前保存、点击后恢复物理光标（A3 日志断言用）
  [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT lpPoint);
  [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdcBlt, uint nFlags);
  [DllImport("user32.dll")] public static extern IntPtr SendMessageTimeout(IntPtr h, uint msg, UIntPtr wParam, IntPtr lParam, uint fuFlags, uint uTimeout, out IntPtr lpdwResult);
  [DllImport("user32.dll")] public static extern bool ScreenToClient(IntPtr h, ref POINT lpPoint);
  [DllImport("user32.dll")] public static extern IntPtr WindowFromPoint(POINT p);
  [DllImport("user32.dll")] public static extern IntPtr ChildWindowFromPointEx(IntPtr h, POINT p, uint flags);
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
  public delegate bool EnumProc(IntPtr h, IntPtr lp);
}
"@
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Foundation, ContentType = WindowsRuntime]
$asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]
function Await($op,$t){ $m=$asTask.MakeGenericMethod($t); $x=$m.Invoke($null,@($op)); $x.Wait(-1)|Out-Null; return $x.Result }

[void][L32]::SetProcessDPIAware()
# 2026-10-08 修：原来是 '$env:APPDATA\AppData\Local\Programs\...' —— APPDATA 后面
# 又拼了一段 AppData\Local，拼出C:\Users\Hunter\AppData\Roaming\AppData\Local\...
# 这个路径不存在，于是 Test-Path 恒为 false，日志只打 "EXE MISSING" 就一路等超时。
# 2026-10-07 及之前能跑是因为那次实例是别的脚本先拉起来的，本脚本走的是
# "existing window" 分支，从没验证过 $exe。
$exe=Join-Path $env:LOCALAPPDATA 'Programs\LobsterAI\LobsterAI.exe'
$AppProcess='LobsterAI'
# 2026-10-08 修：这三行原来用单引号，$root 不会被展开，实际路径是字面量
# "$root\logs\lobsterai_shot.png"。GDI+ 保存到不存在的目录 →
# "使用"2"个参数调用"Save"时发生异常:"GDI+ 中发生一般性错误。"，
# Get-OcrLines 每次带 pngPath 都会炸，整条 OCR 链路直接崩在第一张截图上。
$shotPath = Join-Path $root 'logs\lobsterai_shot.png'
$ocrPath  = Join-Path $root 'logs\lobsterai_explore_ocr.txt'
$frameDir = Join-Path $root 'logs'

function Get-PidSet { $s=@{}; Get-Process $AppProcess -ErrorAction SilentlyContinue | ForEach-Object { $s[[uint32]$_.Id]=$true }; return $s }

# --- 现场恢复函数组（必须定义在启动流程之前）---------------------------
# 2026-10-08 修：这三个函数原先定义在脚本中段（Restore-Scene 在 ~279 行），
# 但启动流程里的两处早退分支（-NoLaunch 未运行 / NO WINDOW）在 ~128/~142 行
# 就调用 Restore-Scene。PowerShell 顺序执行，调用时函数尚未定义 →
# "无法将"Restore-Scene"项识别为 cmdlet"，早退路径直接崩在清理上。
$script:SavedForeground=[IntPtr]::Zero
function Save-Foreground {
    if($script:SavedForeground -eq [IntPtr]::Zero){
        $f=[L32]::GetForegroundWindow()
        if($f -ne $hwnd){ $script:SavedForeground=$f }
    }
}
function Restore-Foreground {
    try{
        if($script:SavedForeground -ne [IntPtr]::Zero){
            # 用户已经切走并在操作时不要再抢回来。
            # 2026-12-19：前台还是我们刚激活的客户端时不要看 idle——自己的
            # mouse_event 点击/Alt 会把 idle 刷成 0~2s，那样每轮都误判「用户
            # 正在操作」，窗口就留在前台了（与 AutoClaw 同一处误判）。$hwnd
            # 还没取到时（早退/异常分支）退回原来的 idle 判断。
            $cur = [L32]::GetForegroundWindow()
            $unknown = ($null -eq $hwnd -or $hwnd -eq [IntPtr]::Zero)
            if (($unknown -or $cur -ne $hwnd) -and [L32]::IdleMs() -lt 8000) { [void](Log "restore-foreground: 用户正在操作，跳过抢回前台"); return }
            [void][L32]::SetForegroundWindow($script:SavedForeground)
        }
    }catch{}
}

# 方案甲 M1/M4 必须定义在任何调用点之前（本脚本函数是顺序生效的：
# 启动流程的早退分支在文件中后部函数定义执行前就可能触发 Close-LaunchedApp）。
function Move-OffscreenNow {
    # M1：整窗停到主屏左界外。SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE(0x0015)——
    # 绝不激活。坐标用实测宽度动态计算（R7：多显示器/DPI 不写死）。
    if (-not $Offscreen) { return }
    if ($hwnd -eq [IntPtr]::Zero) { return }
    $cr = New-Object L32+RECT
    [L32]::GetWindowRect($hwnd, [ref]$cr) | Out-Null
    $w = $cr.Right - $cr.Left
    if ($w -le 0) { return }
    [void][L32]::SetWindowPos($hwnd, [IntPtr]::Zero, (-($w + 64)), 0, 0, 0, 0x0015)
}

function Restore-OriginalRect {
    # M4：关闭前把窗口移回启动 rect，防 Electron 持久化屏外位置（R1）。
    # 幂等：恢复过后清空 OriginalRect，重复调用安全。
    if (-not $script:OriginalRect) { return }
    if ($hwnd -eq [IntPtr]::Zero) { return }
    try {
        $r = $script:OriginalRect
        # 位置和尺寸都还原；只回位置会让 Reset-WindowRect 改过的尺寸永久留下。
        [void][L32]::SetWindowPos($hwnd, [IntPtr]::Zero, $r.Left, $r.Top,
            ($r.Right - $r.Left), ($r.Bottom - $r.Top), 0x0014)
        $chk = New-Object L32+RECT
        [L32]::GetWindowRect($hwnd, [ref]$chk) | Out-Null
        # A3 断言：关闭前 rect == 启动 rect
        Log ("restore-rect: now " + $chk.Left + "," + $chk.Top + " " + ($chk.Right-$chk.Left) + "x" + ($chk.Bottom-$chk.Top) + " (expect " + $r.Left + "," + $r.Top + " " + ($r.Right-$r.Left) + "x" + ($r.Bottom-$r.Top) + ")")
        if ($script:WasMinimized) {
            [void][L32]::ShowWindow($hwnd, 6)   # SW_MINIMIZE：原来最小化就还它最小化
            Log "restore-rect: minimized (was iconic)"
        }
        $script:OriginalRect = $null
    } catch { try { Log ("restore-rect failed: " + $_.Exception.Message) } catch { } }
}

function Close-LaunchedApp {
    # 方案甲 M4：任何收尾之前先把窗口移回启动 rect——Electron 会把窗口位置
    # 持久化进自己的 config，留着屏外位置关闭，下次冷启动窗口还在屏外。
    # 与是否关闭无关：不关闭也得还回用户可见位置。
    Restore-OriginalRect
    if (-not $script:LaunchedByUs) { Log "cleanup: skipped (was already running)"; return }
    # 只关本次拉起的进程树：按进程名枚举会把用户中途自己打开的实例一起关掉。
    if ($script:LaunchedPid -le 0) {
        Log "cleanup: launched pid unknown, skip closing to avoid killing user's instance"
        return
    }
    Log ("closing the client we launched (pid=" + $script:LaunchedPid + ")")
    Start-Sleep -Seconds 2
    $mine = @(Get-Process -Id $script:LaunchedPid -ErrorAction SilentlyContinue)
    foreach($p in $mine){
        try { $p.CloseMainWindow() | Out-Null } catch { }
    }
    Start-Sleep -Seconds 5
    try { taskkill /PID $script:LaunchedPid /T /F 2>$null | Out-Null } catch { }
}
# 运行结束一律恢复现场：关掉本次自己拉起的实例（签到前就开着的保留），
# 并把前台还给运行前那个窗口。失败也不留窗口——无人值守跑完桌面不该堆着客户端。
function Restore-Scene { Close-LaunchedApp; Restore-Foreground }

function Find-AppWindow($pids) {
    # 2026-10-04 取证结论（logs/_lobster_windows.json）：
    #   LobsterAI 同一 pid(9780) 下同时存在两个 BrowserWindow，与 MiniMax 同构。
    #     hwnd 1050762  Chrome_WidgetWin_0  title=""                392,392 2880x1511  纯黑 RGB(0,0,0)
    #     hwnd 1311006  Chrome_WidgetWin_1  title="LobsterAI"     158,0   1964x1216  正常内容
    #   黑窗面积 4.35M > 真身 2.39M —— 旧实现"按面积取最大"必然选中黑窗，
    #   导致 PrintWindow 抓到全黑、坐标全错、点击落到屏幕外，表现为 no claim path worked。
    # 修复：先按硬条件过滤（可见 + 有标题 + 非 WidgetWin_0），再按面积取最大。
    $script:BestHwnd=[IntPtr]::Zero; $script:BestArea=0
    if($pids.Count -eq 0){ return [IntPtr]::Zero }
    $cb=[L32+EnumProc]{
        param($h,$lp)
        $o=[uint32]0; [L32]::GetWindowThreadProcessId($h,[ref]$o)|Out-Null
        if($pids.ContainsKey($o)){
            $r=New-Object L32+RECT; [L32]::GetWindowRect($h,[ref]$r)|Out-Null
            $w=$r.Right-$r.Left; $hh=$r.Bottom-$r.Top
            if($w -le 500 -or $hh -le 400){ return $true }
            # 硬条件 1：必须可见。黑窗冷启动瞬间可能 visible，过一会自己隐藏；
            # 这里只挡"始终不可见"的那些，真正靠条件 2/3 区分。
            if(-not [L32]::IsWindowVisible($h)){ return $true }
            # 硬条件 2：必须有非空标题。真身标题恒为 "LobsterAI"，
            # Chrome_WidgetWin_0 / IME / Base_PowerMessageWindow 全是空标题。
            $sb=New-Object System.Text.StringBuilder 256
            [L32]::GetWindowText($h,$sb,256)|Out-Null
            if([string]::IsNullOrWhiteSpace($sb.ToString())){ return $true }
            # 硬条件 3：显式排除 Chromium 的辅助窗口类。
            $cn=New-Object System.Text.StringBuilder 256
            [L32]::GetClassName($h,$cn,256)|Out-Null
            if($cn.ToString() -eq 'Chrome_WidgetWin_0'){ return $true }
            if(($w*$hh) -gt $script:BestArea){ $script:BestHwnd=$h; $script:BestArea=$w*$hh }
        }
        return $true
    }
    [L32]::EnumWindows($cb,[IntPtr]::Zero)|Out-Null
    return $script:BestHwnd
}

function Find-ByTitle {
    $script:TBest=[IntPtr]::Zero; $script:TArea=0
    $cb=[L32+EnumProc]{
        param($h,$lp)
        if([L32]::IsWindowVisible($h)){
            $sb=New-Object System.Text.StringBuilder 256
            [L32]::GetWindowText($h,$sb,256)|Out-Null
            if($sb.ToString() -match '(?i)lobster'){
                $r=New-Object L32+RECT; [L32]::GetWindowRect($h,[ref]$r)|Out-Null
                $w=$r.Right-$r.Left; $hh=$r.Bottom-$r.Top
                if($w-gt 500 -and $hh -gt 400 -and ($w*$hh) -gt $script:TArea){ $script:TBest=$h; $script:TArea=$w*$hh }
            }
        }
        return $true
    }
    [L32]::EnumWindows($cb,[IntPtr]::Zero)|Out-Null
    return $script:TBest
}

function Restore-HiddenAppWindow($pids) {
    # 2026-10-29：关到托盘时主窗口 WS_VISIBLE=off，Find-AppWindow 只认可见窗口，
    # 旧流程会误判「没开」并再拉起一个实例。先把最大的隐藏主窗口还原。
    if($pids.Count -eq 0){ return [IntPtr]::Zero }
    $script:RHwnd=[IntPtr]::Zero; $script:RArea=0
    $cb=[L32+EnumProc]{
        param($h,$lp)
        $o=[uint32]0; [L32]::GetWindowThreadProcessId($h,[ref]$o)|Out-Null
        if($pids.ContainsKey($o)){
            if([L32]::IsWindowVisible($h)){ return $true }
            $r=New-Object L32+RECT; [L32]::GetWindowRect($h,[ref]$r)|Out-Null
            $w=$r.Right-$r.Left; $hh=$r.Bottom-$r.Top
            if($w -le 500 -or $hh -le 400){ return $true }
            $sb=New-Object System.Text.StringBuilder 256
            [L32]::GetWindowText($h,$sb,256)|Out-Null
            if([string]::IsNullOrWhiteSpace($sb.ToString())){ return $true }
            $cn=New-Object System.Text.StringBuilder 256
            [L32]::GetClassName($h,$cn,256)|Out-Null
            if($cn.ToString() -eq 'Chrome_WidgetWin_0'){ return $true }
            if(($w*$hh) -gt $script:RArea){ $script:RArea=$w*$hh; $script:RHwnd=$h }
        }
        return $true
    }
    [L32]::EnumWindows($cb,[IntPtr]::Zero)|Out-Null
    if($script:RHwnd -eq [IntPtr]::Zero){ return [IntPtr]::Zero }
    Log ("main window hidden (tray?); restoring hwnd="+$script:RHwnd)
    [void][L32]::ShowWindow($script:RHwnd,9)
    Start-Sleep -Milliseconds 900
    return $script:RHwnd
}

$pidSet = Get-PidSet
$script:LaunchedByUs = $false
$script:LaunchedPid = 0
Log ("preexisting procs="+$pidSet.Count)
$hwnd=[IntPtr]::Zero
if($pidSet.Count -gt 0){ $hwnd = Find-AppWindow $pidSet; Log ("existing window="+$hwnd) }
if($hwnd -eq [IntPtr]::Zero -and $pidSet.Count -gt 0){
    $restored = Restore-HiddenAppWindow $pidSet
    if($restored -ne [IntPtr]::Zero){
        $hwnd = Find-AppWindow $pidSet
        Log ("after hidden-window restore, window="+$hwnd)
    }
}

if($hwnd -eq [IntPtr]::Zero -and $NoLaunch){
    Log "NoLaunch set and app not running"
    Restore-Scene; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"notfound","detail":"app not running (run the launcher first)"}',(New-Object System.Text.UTF8Encoding($false))) }
    exit 1
}
if($hwnd -eq [IntPtr]::Zero -and $pidSet.Count -eq 0){
    if(Test-Path $exe){
        Log "launching LobsterAI"
        $proc = Start-Process $exe -PassThru
        $script:LaunchedByUs = $true
        $script:LaunchedPid = [int]$proc.Id
        Log ("launched pid="+$script:LaunchedPid)
    } else { Log "EXE MISSING" }
    $dl=(Get-Date).AddSeconds(70)
    while((Get-Date) -lt $dl){
        Start-Sleep -Seconds 2
        $pidSet = Get-PidSet
        $hwnd = Find-AppWindow $pidSet
        if($hwnd -ne [IntPtr]::Zero){ Log ("window appeared hwnd="+$hwnd); break }
    }
}
if($hwnd -eq [IntPtr]::Zero){ $hwnd = Find-ByTitle; if($hwnd -ne [IntPtr]::Zero){ Log ("found by title hwnd="+$hwnd) } }
if($hwnd -eq [IntPtr]::Zero){ Restore-Scene; Log "NO WINDOW"; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"notfound","detail":"no main window"}',(New-Object System.Text.UTF8Encoding($false))) } exit 1 }

# 2026-10-03: 冷启动会把窗口恢复到 (441,441) 2880x1511 —— 右下角 (3321,1952) 远超
# 屏幕 2880x1800，大半内容落在屏幕外。表现是 OCR 只看到 10 行、侧栏底部永远不出现，
# ready 判定卡死 2 分钟然后 "no claim path worked"。窗口越界就强制拉回屏幕内。
$sw=[L32]::GetSystemMetrics(0); $sh=[L32]::GetSystemMetrics(1)
function Reset-WindowRect {
    param([IntPtr]$h)
    $rr=New-Object L32+RECT; [L32]::GetWindowRect($h,[ref]$rr)|Out-Null
    $rx=$rr.Left; $ry=$rr.Top; $rw=$rr.Right-$rr.Left; $rh=$rr.Bottom-$rr.Top
    if($rw -le 0 -or $rh -le 0){ return $false }
    $over = ($rx -lt 0) -or ($ry -lt 0) -or (($rx+$rw) -gt $sw) -or (($ry+$rh) -gt $sh)
    if(-not $over){ return $false }
    $nw=[Math]::Min($rw,$sw); $nh=[Math]::Min($rh,$sh)
    Log ("rect offscreen: "+$rx+","+$ry+" "+$rw+"x"+$rh+" (screen "+$sw+"x"+$sh+") -> move to 0,0 "+$nw+"x"+$nh)
    [void][L32]::SetWindowPos($h,[IntPtr]::Zero,0,0,$nw,$nh,0x0004)  # SWP_NOZORDER
    Start-Sleep -Milliseconds 600
    return $true
}

$script:WasMinimized = [L32]::IsIconic($hwnd)
[void][L32]::ShowWindow($hwnd,9); Start-Sleep -Milliseconds 400
[void](Reset-WindowRect $hwnd)
# 屏外模式下抢前台无收益且打扰用户焦点（方案甲），直接跳过
if (-not $Offscreen) { [void][L32]::SetForegroundWindow($hwnd); Start-Sleep -Milliseconds 700 }
$r=New-Object L32+RECT; [L32]::GetWindowRect($hwnd,[ref]$r)|Out-Null
$winX=$r.Left; $winY=$r.Top; $winW=$r.Right-$r.Left; $winH=$r.Bottom-$r.Top
Log ("RECT="+$winX+","+$winY+" "+$winW+"x"+$winH)

# --- 方案甲 M1：窗口整窗停到主屏左界外，识别全后台化 -------------------------
# 窗口仍在默认桌面（DWM 正常合成，PrintWindow 可用），只是不可见、绝不激活。
# 原 rect（已被 Reset-WindowRect 钳回屏内，残留屏外位置也会被它拨回——R1 双保险）
# 存入 $script:OriginalRect，Close-LaunchedApp/Restore-Scene 收尾前恢复（M4）；
# $winX/$winY 保持原位语义，供移回点击用。
$script:OriginalRect = $null
if ($Offscreen) {
    $script:OriginalRect = $r
    Move-OffscreenNow
    Log ("step: 窗口已停到屏外（原 rect " + $winX + "," + $winY + " " + $winW + "x" + $winH + "）")
}

# --- OCR engine (built once) ---
$eng=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage([Windows.Globalization.Language]::new("zh-Hans-CN"))
if(-not $eng){ $eng=[Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages() }
Log ("OCR engine="+$eng.RecognizerLanguage.LanguageTag)

function Test-Blank($bmp){
    $f=$bmp.GetPixel([int]($winW/2),[int]($winH/2))
    for($i=1;$i -le 8;$i++){
        $px=[int]($winW*$i/9)
        for($j=1;$j -le 8;$j++){
            $py=[int]($winH*$j/9)
            $c=$bmp.GetPixel($px,$py)
            if($c.R -ne $f.R -or $c.G -ne $f.G -or $c.B -ne $f.B){ return $false }
        }
    }
    return $true
}

function Get-OcrLines($pngPath) {
    # 方案甲 R2：屏外窗口受 backgroundThrottling 影响，首帧可能 2-8s 才画出
    # 内容（PoC 实测）——PrintWindow 抓到空白帧时重试（2s 间隔，上限 30s），
    # 且绝不走 CopyFromScreen 兜底：屏外坐标的屏幕捕获拍到的是用户屏幕内容。
    # 2026-10-30：上限 15→5（30s→8s）。10-27 出现过连续 8 次空白帧、每次 30s，
    # 直接把 240s 外层预算吃光、签到判 failed；持续空白时多等也自愈不了。
    $maxTry = 1
    if ($Offscreen) { $maxTry = 5 }
    $bmp = $null
    $stillBlank = $false
    for ($tryN = 1; $tryN -le $maxTry; $tryN++) {
        $bmp=New-Object System.Drawing.Bitmap($winW,$winH)
        $g=[System.Drawing.Graphics]::FromImage($bmp)
        # PrintWindow captures the window itself: works while occluded / not in
        # front, and also when parked off-screen（同一桌面，DWM 照常合成）.
        $hdc=$g.GetHdc()
        $pw=[L32]::PrintWindow($hwnd,$hdc,2)
        $g.ReleaseHdc($hdc)
        if ($pw -and -not (Test-Blank $bmp)) { $g.Dispose(); break }
        if (-not $Offscreen) {
            $g.CopyFromScreen($winX,$winY,0,0,$bmp.Size)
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
    # 2026-11-17 空白帧兜底：4K(3840x2160) 下连续 5 帧 PrintWindow 空白时
    # （00:03/00:26/10:26 三轮全超时的根因，与 1080p 不复现；单因素 PoC 无法
    # 复现——嫌疑 GameViewer 虚拟屏拓扑变化 / DComp surface 抓取失败，随环境
    # 波动），短暂把窗口按原 rect 移回屏内曝光 0.6s（TOPMOST+NOACTIVATE，
    # AutoClaw BringBack 同款口径）用 CopyFromScreen 直接抓屏幕像素——屏内
    # 屏幕捕获拍到的一定是本窗口内容，四类根因全部免疫。抓完立即停回屏外。
    # ⚠️ 分支门只看 Test-Blank 不看 $pw：22:02 轮实测屏外 DWM 不合成时
    # PrintWindow 直接返回 false，带 $pw 门会让兜底永远不触发。
    if ($Offscreen -and (Test-Blank $bmp)) {
        $stillBlank = $true
        Log "step: 连续空白帧未自愈，启用屏内曝光捕获（TOPMOST 0.6s）"
        $bmp.Dispose()
        [L32]::SetWindowPos($hwnd, [IntPtr](-1), $winX, $winY, $winW, $winH, 0x51) | Out-Null  # HWND_TOPMOST, NOSIZE|NOACTIVATE|SHOWWINDOW
        Start-Sleep -Milliseconds 600
        $bmp=New-Object System.Drawing.Bitmap($winW,$winH)
        $g=[System.Drawing.Graphics]::FromImage($bmp)
        $g.CopyFromScreen($winX,$winY,0,0,$bmp.Size)
        $g.Dispose()
        [L32]::SetWindowPos($hwnd, [IntPtr](-2), -($winW+64), 0, $winW, $winH, 0x15) | Out-Null  # NOTOPMOST，停回屏外
        if (Test-Blank $bmp) {
            Log "step: 曝光捕获仍空白（窗口被主人窗口完全遮挡且透明渲染？），放弃本次捕获"
        } else {
            Log "step: 曝光捕获成功"
            $stillBlank = $false
        }
    }
    if($pngPath){ $bmp.Save($pngPath,[System.Drawing.Imaging.ImageFormat]::Png) }
    $ms=New-Object System.IO.MemoryStream
    $bmp.Save($ms,[System.Drawing.Imaging.ImageFormat]::Png)
    $bmp.Dispose()
    $stream=New-Object Windows.Storage.Streams.InMemoryRandomAccessStream
    $dw=New-Object Windows.Storage.Streams.DataWriter($stream.GetOutputStreamAt(0))
    $dw.WriteBytes($ms.ToArray())
    Await ($dw.StoreAsync()) ([uint32])|Out-Null
    Await ($dw.FlushAsync()) ([bool])|Out-Null
    $dec=Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $sbmp=Await ($dec.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $res=Await ($eng.RecognizeAsync($sbmp)) ([Windows.Media.Ocr.OcrResult])
    $lines=@()
    foreach($ln in $res.Lines){
        $t=($ln.Text-replace "\s","")
        if([string]::IsNullOrWhiteSpace($t)){ continue }
        $minX=999999;$minY=999999;$maxX=0;$maxY=0
        foreach($wd in $ln.Words){ $br=$wd.BoundingRect; if($br.X-lt$minX){$minX=[int]$br.X} if($br.Y-lt$minY){$minY=[int]$br.Y} if(($br.X+$br.Width)-gt$maxX){$maxX=[int]($br.X+$br.Width)} if(($br.Y+$br.Height)-gt$maxY){$maxY=[int]($br.Y+$br.Height)} }
        $lines += @{ text=$t; x=$minX; y=$minY; w=($maxX-$minX); h=($maxY-$minY) }
    }
    return $lines
}

# --- 方案甲：屏外点击的三级机制（M1/M4 的定义在文件头部，调用点更早） --------

function Send-SynthMouse([int]$ax, [int]$ay, [switch]$HoverOnly) {
    # 合成鼠标消息（WM_MOUSEMOVE/WM_LBUTTONDOWN/UP）送到窗口消息队列。
    # 与窗口屏幕位置无关：客户区相对坐标在屏外同样有效（方案甲第一级，
    # 零屏幕暴露）。坐标一律按窗口**当前**位置换算：非屏外模式等同于原逻辑。
    $cr = New-Object L32+RECT
    [L32]::GetWindowRect($hwnd, [ref]$cr) | Out-Null
    $sx = $cr.Left + $ax
    $sy = $cr.Top + $ay

    # Prefer the real top-most window at the point (Electron/CEF popups may be
    # separate windows), verifying the process.（屏外时 WindowFromPoint 命中
    # 不到任何窗口，target 自然落回主窗口。）
    $sp=[L32+POINT]::new(); $sp.X=$sx; $sp.Y=$sy
    $top=[L32]::WindowFromPoint($sp)
    $target=$hwnd
    if($top -ne [IntPtr]::Zero){
        $pt=[uint32]0; [L32]::GetWindowThreadProcessId($top,[ref]$pt)|Out-Null
        $pm=[uint32]0; [L32]::GetWindowThreadProcessId($hwnd,[ref]$pm)|Out-Null
        if($pt -eq $pm){ $target=$top }
    }
    $cp=[L32+POINT]::new(); $cp.X=$sx; $cp.Y=$sy
    [L32]::ScreenToClient($target,[ref]$cp)|Out-Null
    for($k=0;$k -lt 4;$k++){
        $c=[L32]::ChildWindowFromPointEx($target,$cp,1)
        if($c -eq [IntPtr]::Zero -or $c -eq $target){ break }
        $target=$c
        $cp.X=$sx; $cp.Y=$sy
        [L32]::ScreenToClient($target,[ref]$cp)|Out-Null
    }
    $lp=[IntPtr]((($cp.Y -band 0xFFFF)*65536) -bor ($cp.X -band 0xFFFF))
    $res=[IntPtr]::Zero
    [L32]::SendMessageTimeout($target,0x0200,[UIntPtr]::Zero,$lp,0,1000,[ref]$res)|Out-Null
    $script:LastSynthTarget = $target
    if ($HoverOnly) { return $true }
    Start-Sleep -Milliseconds 150
    $r1=[L32]::SendMessageTimeout($target,0x0201,[UIntPtr]::new([uint64]1),$lp,0,1500,[ref]$res)
    Start-Sleep -Milliseconds 90
    $r2=[L32]::SendMessageTimeout($target,0x0202,[UIntPtr]::Zero,$lp,0,1500,[ref]$res)
    return ($r1 -ne [IntPtr]::Zero -and $r2 -ne [IntPtr]::Zero)
}

function Send-SynthEsc {
    # ESC 的屏外等价物：SendKeys/keybd_event 会落到用户的前台窗口，绝不能发；
    # WM_KEYDOWN/UP 直投客户端消息队列，与位置无关。
    $res = [IntPtr]::Zero
    [L32]::SendMessageTimeout($hwnd, 0x0100, [UIntPtr]::new([uint64]0x1B), [IntPtr]::Zero, 0, 1000, [ref]$res) | Out-Null
    Start-Sleep -Milliseconds 60
    [L32]::SendMessageTimeout($hwnd, 0x0101, [UIntPtr]::new([uint64]0x1B), [IntPtr]::Zero, 0, 1000, [ref]$res) | Out-Null
}

function Invoke-AtPoint([int]$ax, [int]$ay) {
    # 方案甲 M2（第二级）：UIA InvokePattern。COM 与窗口位置无关，屏外也能
    # Invoke。找 BoundingRectangle 包含目标点且支持 Invoke 的最小元素。
    # 任何异常都视为「找不到」——调用方继续走 BringBack-Click（R5：Invoke
    # 后是否真点中，由原有点击后判据 OCR 复核裁定，这里不做任何重试）。
    try {
        Add-Type -AssemblyName UIAutomationClient -ErrorAction SilentlyContinue
        Add-Type -AssemblyName UIAutomationTypes -ErrorAction SilentlyContinue
        $cr = New-Object L32+RECT
        [L32]::GetWindowRect($hwnd, [ref]$cr) | Out-Null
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
    $sp = [L32+POINT]::new()
    $sp.X = $cx
    $sp.Y = $cy
    $top = [L32]::WindowFromPoint($sp)
    if ($top -eq [IntPtr]::Zero) { return $false }
    $pidTop = [uint32]0
    [L32]::GetWindowThreadProcessId($top, [ref]$pidTop) | Out-Null
    $pidMain = [uint32]0
    [L32]::GetWindowThreadProcessId($hwnd, [ref]$pidMain) | Out-Null
    return ($pidTop -eq $pidMain)
}

function BringBack-Click([int]$ax, [int]$ay, [int]$Clicks = 1) {
    # 方案甲 M3（第三级）：窗口移回点击位 → 保存光标 → 真实点击 → 恢复光标
    # → 移回屏外。点击位默认原位，被遮挡则试 (0,0)，再不行放弃（pending 由
    # 后继判据裁定，不重试——SAFETY 第 3 条）。
    $spots = @(@($winX, $winY), @(0, 0))
    $placed = $false
    $cx = 0
    $cy = 0
    # 2026-10-25：移回屏内时临时提为 TOPMOST（0x0011=NOSIZE|NOACTIVATE，不抢焦点），
    # 否则主人前台有窗口时点击位顶层永远是别人的窗口，两个落点都被 R3 拦下，
    # 真实点击根本发不出去（10-25 00:09 本机实测：chip 只发了合成消息，msg-ok 但
    # 界面毫无反应，后续 panel 路径也读不到「立即领取」）。点完立刻降回。
    foreach ($s in $spots) {
        [void][L32]::SetWindowPos($hwnd, [IntPtr](-1), $s[0], $s[1], 0, 0, 0x0011)
        Start-Sleep -Milliseconds 300
        $cx = $s[0] + $ax
        $cy = $s[1] + $ay
        if (Test-ClickVisible $cx $cy) { $placed = $true; break }
        Log ("bringback: spot " + $s[0] + "," + $s[1] + " 被遮挡")
    }
    if (-not $placed) {
        Log "bringback: 两个点击位都被遮挡，跳过真实点击"
        [void][L32]::SetWindowPos($hwnd, [IntPtr](-2), 0, 0, 0, 0, 0x0013)
        Move-OffscreenNow
        return
    }
    $saved = [L32+POINT]::new()
    [L32]::GetCursorPos([ref]$saved) | Out-Null
    # 2026-11-11：先等静默、再抢前台；等到超时仍活跃就放弃本次真实点击。
    if (-not (Wait-InputQuiet 320 20000)) {
        Log "bringback: 用户持续操作，放弃本次真实点击"
        [void][L32]::SetWindowPos($hwnd, [IntPtr](-2), 0, 0, 0, 0, 0x0013)
        Move-OffscreenNow
        return
    }
    # 2026-10-25：与 Trae 同一坑——窗口未激活时 Chromium/React 可能吞掉第一次真实
    # 点击（只完成激活）。chip / 用户栏都是动作入口，点击前显式抢一次前台，
    # 点完 Restore-Foreground 还给主人。
    Save-Foreground
    try { [void](Ensure-Foreground) } catch { }
    Start-Sleep -Milliseconds 150
    $clicked = $false
    try {
        for ($attempt = 1; $attempt -le 2 -and -not $clicked; $attempt++) {
            if ($attempt -gt 1) { [void](Wait-InputQuiet 320 20000) }
            [void][L32]::SetCursorPos($cx, $cy)
            Start-Sleep -Milliseconds 120
            if (-not (Test-CursorAt $cx $cy)) {
                [void](Log ("bringback: 光标被挪走（attempt " + $attempt + "），不盲点"))
                continue
            }
            if ([L32]::GetForegroundWindow() -ne $hwnd) {
                # 2026-11-17：不再 break。四轮"前台已被切走"实为 ForegroundLock
                # 误报——计划任务后台进程 SetForegroundWindow 被系统前台锁定拒
                # 绝（主人未动鼠标、探针证明光标零漂移），Ensure-Foreground 必
                # 然失败。而 BringBack 已把窗口置 TOPMOST，z-order 顶端保证点击
                # 落点在本窗口（且前置 R3 遮挡检查已排除被盖场景），前台归属不
                # 影响点击命中，记录事实后继续点击。
                [void](Log ("bringback: 前台不是本窗口（ForegroundLock？），TOPMOST 在位直接点击"))
            }
            # 2026-11-16：Chromium 首击只完成焦点切换是 AutoClaw/Trae 实证过的坑
            # （面板菜单行单真点 3 帧无变化）；$Clicks=2 时 180ms 间隔连点两下，
            # 与 AutoClaw 签到按钮同一口径。
            for ($ci2 = 1; $ci2 -le [Math]::Max(1, $Clicks); $ci2++) {
                [L32]::mouse_event(0x0002, 0, 0, 0, [UIntPtr]::Zero)
                [L32]::mouse_event(0x0004, 0, 0, 0, [UIntPtr]::Zero)
                Log ("bringback: real click " + $ci2 + "/" + [Math]::Max(1, $Clicks) + " @ " + $cx + "," + $cy + " (cursor saved " + $saved.X + "," + $saved.Y + ")")
                if ($ci2 -lt $Clicks) { Start-Sleep -Milliseconds 180 }
            }
            $clicked = $true
        }
        # 点完立刻还原光标（旧版要等 finally，多占用主人鼠标几十毫秒）
        [void][L32]::SetCursorPos($saved.X, $saved.Y)
        if (-not $clicked) {
            # 文案修正（2026-11-17）：这条日志曾覆盖所有失败路径——前台检查
            # break 时也会打"光标两次都被挪走"，严重误导排查（光标其实没动）。
            [void](Log ("bringback: 点击未完成（前台/光标检查未通过），放弃 @ " + $cx + "," + $cy))
        }
    } finally {
        # R4：任何异常路径都要恢复光标并重新停到屏外
        [void][L32]::SetCursorPos($saved.X, $saved.Y)
        $now = [L32+POINT]::new()
        [L32]::GetCursorPos([ref]$now) | Out-Null
        # A3 断言：点击前后 GetCursorPos 一致
        Log ("bringback: cursor restored " + $now.X + "," + $now.Y + " (expect " + $saved.X + "," + $saved.Y + ")")
        # 摘掉 TOPMOST（0x0013=NOSIZE|NOMOVE|NOACTIVATE），否则窗口回屏内后会一直钉在最上层
        [void][L32]::SetWindowPos($hwnd, [IntPtr](-2), 0, 0, 0, 0, 0x0013)
        # 把前台还给主人原来的窗口，再回屏外
        Restore-Foreground
        Move-OffscreenNow
    }
}

function Click-At([int]$ax, [int]$ay, [switch]$SkipSynth) {
    $cr = New-Object L32+RECT
    [L32]::GetWindowRect($hwnd, [ref]$cr) | Out-Null
    $sx = $cr.Left + $ax
    $sy = $cr.Top + $ay

    # 1) Already in front -> real input injection (most reliable).
    #    （屏外模式不走这条：窗口永不抢前台，且屏外坐标不能直接真实点击。）
    if (-not $Offscreen -and [L32]::GetForegroundWindow() -eq $hwnd) {
        [void][L32]::SetCursorPos($sx,$sy)
        Start-Sleep -Milliseconds 150
        [L32]::mouse_event(0x0002,0,0,0,[UIntPtr]::Zero)
        Start-Sleep -Milliseconds 80
        [L32]::mouse_event(0x0004,0,0,0,[UIntPtr]::Zero)
        return
    }

    # 2) No foreground needed: deliver the click into the window's message queue.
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
        # Log 走输出流：失败时返回「日志+$false」非空数组会被判真（2026-10-22 实锤）
        $uiaOut = @(Invoke-AtPoint $ax $ay)
        if ($uiaOut -contains $true) { return }
        BringBack-Click $ax $ay
        return
    }

    # 3) Last resort: real cursor input anyway（非屏外旧行为）.
    [void][L32]::SetCursorPos($sx,$sy)
    Start-Sleep -Milliseconds 150
    [L32]::mouse_event(0x0002,0,0,0,[UIntPtr]::Zero)
    Start-Sleep -Milliseconds 80
    [L32]::mouse_event(0x0004,0,0,0,[UIntPtr]::Zero)
}

# 2026-10-08：此处原有第二处 `$script:LaunchedByUs = $false`，位于启动流程之后，
# 会把 168 行刚置的 true 冲回false → 脚本自己拉起的客户端永远不会被关闭。
# 初始化统一留在 157 行（启动流程之前），此处删除。

function Ensure-Foreground {
    Save-Foreground
    [void][L32]::ShowWindow($hwnd,9)
    Start-Sleep -Milliseconds 300
    [void][L32]::SetForegroundWindow($hwnd)
    Start-Sleep -Milliseconds 500
}

# Startup promo modal ("新用户专享 0.01 解锁 1000积分") covers the whole page and
# blocks everything. Dismiss: ESC first, then click the round X at the modal's
# top-right (~69% width, ~27% height of the window, measured 2026-09-28).
function Dismiss-Ads {
    $cap = Get-OcrLines ""
    # 2027-01-01：统一走共享弹窗规则（popup_rules.json），不再只认「新用户专享」。
    $hit = Find-PopupOverlay $cap $winW $winH
    $adLine = if ($hit) { $hit.Marker } else { $null }
    if(-not $adLine){ return $false }
    Log ("ad modal detected: "+$adLine.text)
    # 屏外模式下 SendKeys 的 ESC 会落到用户的前台窗口（方案甲：绝不打扰），
    # 改用合成 ESC 直投客户端消息队列。
    if ($Offscreen) {
        try { Send-SynthEsc } catch { }
    } else {
        try { $ws=New-Object -ComObject WScript.Shell; $ws.SendKeys("{ESC}") } catch { }
    }
    Start-Sleep -Milliseconds 1500
    $cap2 = Get-OcrLines ""
    if (Find-PopupMarker $cap2) {
        if ($hit.Close) {
            $cx = [int]$hit.Close.x + [int]($hit.Close.w / 2)
            $cy = [int]$hit.Close.y + [int]($hit.Close.h / 2)
            Log ("ad persists, clicking shared close control '" + $hit.Kind + "' at "+$cx+","+$cy)
            Click-At $cx $cy
        } else {
            $cx=[int]($winW*0.690); $cy=[int]($winH*0.274)
            Log ("ad persists, clicking X at "+$cx+","+$cy)
            Click-At $cx $cy
        }
        Start-Sleep -Milliseconds 1500
    }
    return $true
}

# 2026-10-08：Close-LaunchedApp 已上移到启动流程之前（与 Save/Restore-Foreground、
# Restore-Scene 一起），此处删除重复定义。

# --- wait until the loading screen is gone (LobsterAI boots an "AI engine") ---
$lines=@()
$ready=$false
$dl2=(Get-Date).AddSeconds(110)
while((Get-Date) -lt $dl2){
    Start-Sleep -Seconds 6
    $lines = Get-OcrLines ""
    $loading=$false
    foreach($l in $lines){ if($l.text -match '启动中|正在启动|％|%$|加载中'){ $loading=$true; break } }
    Log ("poll lines="+$lines.Count+" loading="+$loading)
    # Not loading is NOT enough: on 2026-10-01 the sidebar rendered only its top
    # half (21 lines, nothing below y=433), so the bottom-left user bar was
    # missing and the claim path was skipped entirely. Keep polling until the
    # sidebar's bottom shows up -- that is the element we actually click.
    if(-not $loading -and $lines.Count -gt 5){
        foreach($l in $lines){
            if($l.x -lt ($winW*0.20) -and $l.y -gt ($winH*0.75)){ $ready=$true; break }
        }
        if($ready){ break }
    }
}
Log ("ready="+$ready)
[void](Dismiss-Ads)

# final capture with screenshot
$lines = Get-OcrLines $shotPath
$out=New-Object System.Collections.ArrayList
[void]$out.Add("RECT="+$winX+","+$winY+" "+$winW+"x"+$winH)
foreach($l in $lines){ [void]$out.Add("LINE | "+$l.text+" | "+$l.x+","+$l.y+" "+$l.w+"x"+$l.h) }
[System.IO.File]::WriteAllText($ocrPath,($out -join "`n"),(New-Object System.Text.UTF8Encoding($false)))
Log ("OCR lines="+$out.Count)

if($Explore){ Log "EXPLORE done (no click)"; Restore-OriginalRect; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"explored","detail":"layout only"}',(New-Object System.Text.UTF8Encoding($false))) } exit 0 }

# --- user-bar locator ----------------------------------------------------
# 2026-10-08 事故：原选择器是 `x<15%W 且 y>80%H 取第一条`。面板展开时该区域
# 同时有「退出登录」(103,1064) 和「我的」(97,1145)，OCR 返回顺序不保证，
# 21:56 那轮 break 在「退出登录」上 → 脚本把登录态点没了，auth_tokens 从
# sqlite 消失（external 也跟着报「未登录」）。
# 修：① 黑名单挡掉菜单行/ ② 优先精确命中「我的」③ 面板已展开时不再重复点。
$script:PanelRowExclusion = '退出登录|退出登陆|立即登录|登录|token|积分礼|邀请|充值|用量|额度|查看|明细|设置|账号'
# 「立即领取」按钮是黑底白字，Windows OCR 经常只认出前两个字（2026-10-10 实证：
# 完整识别过「立即领取」，也识别成过「立即」）。匹配放宽到「立即」，但排除「登录」，
# 否则未登录态的「立即登录」会被当成领取按钮点下去。
$script:ClaimBtnRe = '立即领取|立即领|立即'
# 2026-12-19：广告/付费推广卡上同样有「立即」「领取」字样（冷启动弹的
# 「新用户专享 0.01 解锁 1000 积分」是「立即解锁 0.01 元」），旧规则只排除
# 「登录」，点下去会打开付费/订阅页。宁可 pending 也不误点：统一挡掉这些词。
$script:ClaimBtnBlock = '登录|解锁|订阅|续订|续费|开通|购买|支付|抢购|升级|充值|优惠|折扣'
function Test-ClaimText([string]$text) {
    if ([string]::IsNullOrWhiteSpace($text)) { return $false }
    if ($text -match $script:ClaimBtnBlock) { return $false }
    return ($text -match $script:ClaimBtnRe)
}

function Find-UserBar($lines) {
    $cands = @()
    foreach($l in $lines){
        if($l.x -ge ($winW*0.15) -or $l.y -le ($winH*0.80)){ continue }
        if($l.text -match $script:PanelRowExclusion){ continue }
        $cands += $l
    }
    # 「我的」是锚点，优先；否则取最靠下的一条（用户栏总在面板最底部）
    foreach($l in $cands){ if($l.text -eq '我的' -or $l.text -match '^我的$|^@?我的$'){ return $l } }
    if($cands.Count -eq 0){ return $null }
    return ($cands | Sort-Object { $_.y } -Descending)[0]
}

# 面板是否已展开：左侧出现「每日积分礼」行（收起状态下这行不存在）
function Test-PanelOpen($lines) {
    foreach($l in $lines){
        if($l.x -lt ($winW*0.35) -and $l.text -match '每日积分礼'){ return $true }
    }
    return $false
}

# --- VERIFY: open the bottom-left user bar and read today's check-in state ---
# Phase-2 only: never launches/closes anything else, safe to run repeatedly
# against an already-open client (no extra UAC beyond this run's elevation).
if($Verify){
    # 屏外模式下抢前台无收益且打扰用户焦点（方案甲），直接跳过
    if (-not $Offscreen) { Ensure-Foreground }
    [void](Dismiss-Ads)
    $lines = Get-OcrLines $shotPath
    $panelOpen = Test-PanelOpen $lines
    if($panelOpen){
        Log "verify: panel already open, skip toggling (clicking again would close it)"
    } else {
        $bar = Find-UserBar $lines
        if(-not $bar){ $bar = @{ text="(fallback)"; x=[int]($winW*0.03); y=[int]($winH*0.93); w=140; h=44 } }
        $bx=$bar.x+[int]($bar.w/2); $by=$bar.y+[int]($bar.h/2)
        Log ("verify: click user bar '"+$bar.text+"' at "+$bx+","+$by)
        Click-At $bx $by
    }

    $verdict="unknown"; $hit=""; $unclaimed=$null; $giftRow=$null
    $vi=0
    foreach($delay in @(1500,2000,2500)){
        Start-Sleep -Milliseconds $delay
        $vi++
        $cap = Get-OcrLines ($frameDir+"\lobsterai_verify"+$vi+".png")
        $panel = ($cap | ForEach-Object { $_.text+"@"+$_.x+","+$_.y }) -join " | "
        Log ("verify frame"+$vi+": "+$panel.Substring(0,[Math]::Min(700,$panel.Length)))
        foreach($l in $cap){
            if($l.text -match '今日已签到|已签到|今日已领|已领取|连续签到|签到成功'){ $verdict="claimed"; $hit=$l.text }
            if(-not $giftRow -and $l.x -lt ($winW*0.35) -and $l.text -match '每日积分礼'){ $giftRow=$l }
            if(-not $unclaimed -and $l.x -lt ($winW*0.35) -and (Test-ClaimText $l.text)){ $unclaimed=$l }
        }
        if($verdict -ne "unknown"){ break }
    }
    if($verdict -eq "claimed"){
        Log ("VERIFY claimed: "+$hit)
        Restore-OriginalRect
        if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"ok","detail":"verify: '+$hit+'"}',(New-Object System.Text.UTF8Encoding($false))) }
        exit 0
    }
    if($unclaimed){
        Log ("VERIFY unclaimed: panel still shows the claim button")
        Restore-OriginalRect
        if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"unclaimed","detail":"claim button still shown"}',(New-Object System.Text.UTF8Encoding($false))) }
        exit 2
    }
    # This UI has NO "already claimed" text: after claiming, the 立即领取 button
    # simply disappears from the gift row (and the balance +100). Verified 00:25
    # -> 00:27 on 2026-09-28: 1000 -> 1100 with the button gone.
    if($giftRow){
        Log ("VERIFY claimed: gift row present but claim button gone")
        Restore-OriginalRect
        if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"ok","detail":"claim button gone from gift row"}',(New-Object System.Text.UTF8Encoding($false))) }
        exit 0
    }
    Log ("VERIFY inconclusive")
    Restore-Scene; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"pending","detail":"verify inconclusive"}',(New-Object System.Text.UTF8Encoding($false))) }
    exit 2
}

# --- CLAIM ---
# Path A (preferred, found 2026-09-28): expand the bottom-left user panel; it
# always lists "每日积分礼" with either "立即领取" (unclaimed) or "今日已领"
# (claimed). More reliable than the top-right card, which comes and goes.
# 屏外模式下抢前台无收益且打扰用户焦点（方案甲），直接跳过
if (-not $Offscreen) { Ensure-Foreground }
[void](Dismiss-Ads)
$lines = Get-OcrLines $shotPath

# --- Path C (preferred; user-confirmed 2026-10-01) ---
# The top-right "每日积分礼" chip is ITSELF a claim entry -- clicking it opens
# the claim directly, no need to expand the bottom-left user panel first (that
# panel's OCR came back empty twice tonight, which killed the run). The daily
# gift is NOT served by the client-activities API (slot is always empty), so the
# UI really is the only route. Prefer this chip before the panel path.
$chip=$null
# A cold-started client has not synced its signed-in state yet: on 2026-10-02 the
# sidebar was fully drawn (23 lines, ready=True) but the 每日积分礼 chip was simply
# absent, so every claim path had nothing to act on. Wait for the chip to appear.
# 2026-10-30：75s→15s（间隔 8s→4s）。10-28/10-30 实测 chip 压根不出现，
# 白等 75s 后还是走下面的面板路径且一次就成；冷启动同步慢时 15s 也足够。
$chipDl=(Get-Date).AddSeconds(15)
while((Get-Date) -lt $chipDl){
    foreach($l in $lines){
        if($l.text -match '积分礼' -and $l.x -gt ($winW*0.45)){
            if($null -eq $chip -or $l.x -gt $chip.x){ $chip=$l }
        }
    }
    if($chip){ break }
    Start-Sleep -Seconds 4
    $lines = Get-OcrLines ""
}
Log ("gift chip wait: " + $(if($chip){ "found '"+$chip.text+"'" } else { "NOT FOUND" }))
if($chip){
    $gx=$chip.x+[int]($chip.w/2); $gy=$chip.y+[int]($chip.h/2)
    Log ("top-right gift chip '"+$chip.text+"' at "+$gx+","+$gy)
    # 2026-10-25：这里原来用默认 Click-At，合成消息只要投递成功就 return（msg-ok），
    # 但界面毫无反应——10-24/10-25 连续两天 chip1..3 都是同一帧、没有「立即领取」。
    # chip 是真正的动作入口，必须走真实点击（-SkipSynth → UIA → BringBack）；
    # UIA 若只是「找到并 Invoke 成功」也可能不触发 React onClick，屏外模式直接
    # 用 BringBack 真点，和 AutoClaw 的签到按钮同一口径。
    if ($Offscreen) { BringBack-Click $gx $gy } else { Click-At $gx $gy -SkipSynth }
    $ci=0
    foreach($delay in @(1500,2000,2500)){
        Start-Sleep -Milliseconds $delay
        $ci++
        $cap = Get-OcrLines ($frameDir+"\lobsterai_chip"+$ci+".png")
        $dump = ($cap | ForEach-Object { $_.text+"@"+$_.x+","+$_.y }) -join " | "
        Log ("chip"+$ci+": "+$dump.Substring(0,[Math]::Min(400,$dump.Length)))
        $chipBtn=$null; $chipDone=$null
        foreach($l in $cap){
            if(-not $chipDone -and $l.text -match '今日已领|已领取|本期已完成'){ $chipDone=$l }
            # 2027-01-01：这里原来只排除「登录」，放过了促销按钮「立即解锁」——
            # 点它打开付费页后按钮消失，脚本误判已领取（01:38 假阳性实证）。
            # 改走 Test-ClaimText 共用黑名单（解锁/订阅/升级/购买等）。
            if(-not $chipBtn -and (Test-ClaimText $l.text)){ $chipBtn=$l }
        }
        if($chipDone){
            Log ("chip already: "+$chipDone.text); Close-LaunchedApp
            if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"already","detail":"'+$chipDone.text+'"}',(New-Object System.Text.UTF8Encoding($false))) }
            exit 0
        }
        if($chipBtn){
            $bx3=$chipBtn.x+[int]($chipBtn.w/2); $by3=$chipBtn.y+[int]($chipBtn.h/2)
            Log ("click chip claim btn '"+$chipBtn.text+"' at "+$bx3+","+$by3)
            # -SkipSynth：合成消息对真正动作按钮无效是实证事实，直接 UIA → 移回真实点击
            Click-At $bx3 $by3 -SkipSynth
            foreach($d2 in @(2000,2500)){
                Start-Sleep -Milliseconds $d2
                $f = Get-OcrLines ""
                $chipHit=$null; $btnGone=$true
                foreach($l in $f){
                    if(Test-ClaimText $l.text){ $btnGone=$false }
                    # 收窄弱判据：泛化「成功」会命中促销/弹窗文案，只认明确领取到账词。
                    if(-not $chipHit -and $l.text -match '今日已领|已领取|领取成功|奖励到账'){ $chipHit=$l }
                }
                if($chipHit -or $btnGone){
                    $d = if($chipHit){ $chipHit.text } else { "chip 领取按钮消失，判定已领取" }
                    Log ("chip ok: "+$d); Close-LaunchedApp
                    if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"ok","detail":"'+$d+'"}',(New-Object System.Text.UTF8Encoding($false))) }
                    exit 0
                }
            }
            break
        }
    }
}

$bar = Find-UserBar $lines
if(-not $bar){
    # Same fallback the verify path already uses: the user bar sits at a fixed
    # spot at the bottom-left. Better to click the known coordinate than to give
    # up and lose the day's claim over one missed OCR line.
    $bar = @{ text="(fallback)"; x=[int]($winW*0.03); y=[int]($winH*0.93); w=140; h=44 }
}

$claimBtn=$null; $alreadyHit=$null
if(Test-PanelOpen $lines){
    # 面板已经开着（Path C 走chip 判定后没关）。再点一次用户栏会把它关掉，
    # 后面 3 帧都读不到「立即领取」→ 必然 no claim path worked。直接读当前面板。
    Log "panel already open, skip toggling"
} elseif($bar){
    $bx=$bar.x+[int]($bar.w/2); $by=$bar.y+[int]($bar.h/2)
    Log ("open user panel '"+$bar.text+"' at "+$bx+","+$by)
    # 2026-10-25：同 chip，合成消息 msg-ok 但面板并未展开（OCR 只多了首页静态卡片），
    # 走真实点击。
    if ($Offscreen) { BringBack-Click $bx $by } else { Click-At $bx $by -SkipSynth }
    $pi=0
    foreach($delay in @(1500,2000)){
        Start-Sleep -Milliseconds $delay
        $pi++
        $cap = Get-OcrLines ($frameDir+"\lobsterai_panel"+$pi+".png")
        $dump = ($cap | ForEach-Object { $_.text+"@"+$_.x+","+$_.y }) -join " | "
        Log ("panel"+$pi+": "+$dump.Substring(0,[Math]::Min(500,$dump.Length)))
        foreach($l in $cap){
            if(-not $alreadyHit -and $l.text -match '今日已领|已领取|已签到'){ $alreadyHit=$l }
            if(-not $claimBtn -and $l.x -lt ($winW*0.35) -and (Test-ClaimText $l.text)){ $claimBtn=$l }
        }
        if($claimBtn -or $alreadyHit){ break }
    }
}

# --- 2026-11-16 改版适配：领取入口移入「每日积分礼」页面 ---
# 新版客户端撤掉了右上角 chip，「我的」面板里的「每日积分礼」变成菜单项，
# 点它进入积分页，领取按钮/今日已领在页面内而不在面板行上
# （01:16 实测 panel 帧只有菜单行+积分额度 1328.75，无任何领取按钮）。
# panel 行上找不到按钮时，点面板内的「每日积分礼」行，再到页面里找按钮。
if(-not $claimBtn -and -not $alreadyHit){
    $giftMenu=$null
    foreach($l in $cap){
        if($l.x -lt ($winW*0.35) -and $l.text -match '每日积分礼'){ $giftMenu=$l }
    }
    if(-not $giftMenu){
        # $cap 可能不存在（面板已开 skip toggling 分支没抓帧）：现抓一帧
        $capNow = Get-OcrLines ""
        foreach($l in $capNow){
            if($l.x -lt ($winW*0.35) -and $l.text -match '每日积分礼'){ $giftMenu=$l }
        }
    }
    if($giftMenu){
        $gx2=$giftMenu.x+[int]($giftMenu.w/2); $gy2=$giftMenu.y+[int]($giftMenu.h/2)
        Log ("gift menu row '"+$giftMenu.text+"' at "+$gx2+","+$gy2+" -> open gift page")
        # 双击：单真点实测被 Chromium 首击吞掉（01:22 三帧无变化），与 AutoClaw 同口径
        if ($Offscreen) { BringBack-Click $gx2 $gy2 2 } else { Click-At $gx2 $gy2 -SkipSynth }
        $gBtn=$null; $gDone=$null; $gi=0
        foreach($delay in @(2000,2500,3000)){
            Start-Sleep -Milliseconds $delay
            $gi++
            $gcap = Get-OcrLines ($frameDir+"\lobsterai_gift"+$gi+".png")
            $gdump = ($gcap | ForEach-Object { $_.text+"@"+$_.x+","+$_.y }) -join " | "
            Log ("gift"+$gi+": "+$gdump.Substring(0,[Math]::Min(500,$gdump.Length)))
            foreach($l in $gcap){
                if(-not $gDone -and $l.text -match '今日已领|已领取|本期已完成|已签到'){ $gDone=$l }
                if(-not $gBtn -and (Test-ClaimText $l.text)){ $gBtn=$l }
            }
            if($gDone -or $gBtn){ break }
        }
        if($gDone){
            Log ("gift already: "+$gDone.text); Close-LaunchedApp
            if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"already","detail":"'+$gDone.text+'"}',(New-Object System.Text.UTF8Encoding($false))) }
            exit 0
        }
        if($gBtn){
            $bx4=$gBtn.x+[int]($gBtn.w/2); $by4=$gBtn.y+[int]($gBtn.h/2)
            Log ("click gift page claim btn '"+$gBtn.text+"' at "+$bx4+","+$by4)
            # -SkipSynth：动作按钮必须真实点击（与 chip/panel 同口径）
            Click-At $bx4 $by4 -SkipSynth
            $okHit3=$null
            foreach($delay in @(2000,2500,3000)){
                Start-Sleep -Milliseconds $delay
                $fcap3 = Get-OcrLines ""
                foreach($l in $fcap3){ if($l.text -match '今日已领|已领|领取成功|成功'){ $okHit3=$l } }
                if($okHit3){ break }
            }
            if($okHit3){ Log ("ok marker: "+$okHit3.text); Close-LaunchedApp; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"ok","detail":"'+$okHit3.text+'"}',(New-Object System.Text.UTF8Encoding($false))) } exit 0 }
            Log "clicked gift page claim, no confirm marker"
            Restore-Scene; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"pending","detail":"clicked gift claim, no confirm"}',(New-Object System.Text.UTF8Encoding($false))) }
            exit 2
        }
    }
}

if($alreadyHit){ Log ("already: "+$alreadyHit.text); Close-LaunchedApp; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"already","detail":"'+$alreadyHit.text+'"}',(New-Object System.Text.UTF8Encoding($false))) } exit 0 }

if($claimBtn){
    $cx2=$claimBtn.x+[int]($claimBtn.w/2); $cy2=$claimBtn.y+[int]($claimBtn.h/2)
    Log ("click panel claim btn '"+$claimBtn.text+"' at "+$cx2+","+$cy2)
    # -SkipSynth：合成消息对真正动作按钮无效是实证事实，直接 UIA → 移回真实点击
    Click-At $cx2 $cy2 -SkipSynth
    $okHit=$null
    foreach($delay in @(2000,2500,3000)){
        Start-Sleep -Milliseconds $delay
        $fcap = Get-OcrLines ""
        foreach($l in $fcap){ if($l.text -match '今日已领|已领|领取成功|成功'){ $okHit=$l } }
        if(-not $okHit){
            # This UI gives no "claimed" text: success = the 立即领取 button
            # disappears from the gift row (balance ticks up instead).
            $btnStill=$false; $rowStill=$false
            foreach($l in $fcap){
                if($l.x -lt ($winW*0.35)){
                    if(Test-ClaimText $l.text){ $btnStill=$true }
                    if($l.text -match '每日积分礼'){ $rowStill=$true }
                }
            }
            if($rowStill -and -not $btnStill){ $okHit=@{ text="领取按钮消失，判定已领取" } }
        }
        if($okHit){ break }
    }
    if($okHit){ Log ("ok marker: "+$okHit.text); Close-LaunchedApp; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"ok","detail":"'+$okHit.text+'"}',(New-Object System.Text.UTF8Encoding($false))) } exit 0 }
    Log "clicked panel claim, no confirm marker"
    Restore-Scene; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"pending","detail":"clicked panel claim, no confirm"}',(New-Object System.Text.UTF8Encoding($false))) }
    exit 2
}

# Path B fallback: the top-right daily card
$anchor=$null
foreach($l in $lines){ if($l.text -match '每日积分礼'){ $anchor=$l } }
if(-not $anchor){ foreach($l in $lines){ if($l.text -match '积分礼'){ $anchor=$l } } }
if($anchor){
    $ax=$anchor.x+[int]($anchor.w/2); $ay=$anchor.y+[int]($anchor.h/2)
    Log ("fallback: click top-right card '"+$anchor.text+"' at "+$ax+","+$ay)
    if ($Offscreen) { BringBack-Click $ax $ay } else { Click-At $ax $ay -SkipSynth }
    $foundBtn=$null; $foundAlready=$null; $fi=0
    foreach($delay in @(1500,2000,2500)){
        Start-Sleep -Milliseconds $delay
        $fi++
        $cap = Get-OcrLines ($frameDir+"\lobsterai_frame"+$fi+".png")
        foreach($l in $cap){ if(-not $foundAlready -and $l.text -match '今日已领|已领取|本期已完成'){ $foundAlready=$l } }
        if(-not $foundBtn){ foreach($l in $cap){ if($l.text -match '立即领取|领取|签到' -and $l.text -notmatch $script:ClaimBtnBlock){ $foundBtn=$l } } }
        if($foundAlready){ break }
    }
    if($foundAlready){ Log ("already: "+$foundAlready.text); Close-LaunchedApp; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"already","detail":"'+$foundAlready.text+'"}',(New-Object System.Text.UTF8Encoding($false))) } exit 0 }
    if($foundBtn){
        $bx2=$foundBtn.x+[int]($foundBtn.w/2); $by2=$foundBtn.y+[int]($foundBtn.h/2)
        Log ("click card claim btn '"+$foundBtn.text+"' at "+$bx2+","+$by2)
        # -SkipSynth：合成消息对真正动作按钮无效是实证事实，直接 UIA → 移回真实点击
        Click-At $bx2 $by2 -SkipSynth
        $okHit2=$null
        foreach($delay in @(2000,2500,3000)){
            Start-Sleep -Milliseconds $delay
            $fcap2 = Get-OcrLines ""
            foreach($l in $fcap2){ if($l.text -match '今日已领|已领|领取成功|成功'){ $okHit2=$l } }
            if($okHit2){ break }
        }
        if($okHit2){ Log ("ok marker: "+$okHit2.text); Close-LaunchedApp; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"ok","detail":"'+$okHit2.text+'"}',(New-Object System.Text.UTF8Encoding($false))) } exit 0 }
    }
}

Log "no claim path worked"
Restore-Scene; if($OutFile){ [System.IO.File]::WriteAllText($OutFile,'{"status":"pending","detail":"no claim path worked"}',(New-Object System.Text.UTF8Encoding($false))) }
exit 2
} catch {
    # 方案甲：异常路径也不能把窗口留在屏外（A5），尽力恢复后再退出。
    # Close-LaunchedApp 自带 Restore-OriginalRect + 只关本次拉起的 PID；
    # 再补一次 Restore-Foreground，避免失败后焦点还停在被自己挪过的窗口上。
    try { Close-LaunchedApp } catch { try { Restore-OriginalRect } catch { } }
    try { Restore-Foreground } catch { }
    Log ("ERROR: "+$_.Exception.Message)
}
