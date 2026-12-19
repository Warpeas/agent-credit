# MiniMax Code 每日签到：UIA 真实界面点击（不抢前台、不动鼠标）。
# 1) 找到 MiniMax Code 主窗；给 Chromium 渲染子窗发 WM_GETOBJECT 打开无障碍树
# 2) 找名称含「签到得 / 立即签到」的 Button，InvokePattern.Invoke()
# 3) 按钮消失 = claimed；卡片整体不在 = already（幂等，不误点）
# 4) 把结果写成 JSON（-OutFile），并打印最后一行状态
param(
    [string]$OutFile = "",
    [int]$TimeoutSec = 30
)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type @"
using System; using System.Runtime.InteropServices; using System.Text;
public static class U {
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
  [DllImport("user32.dll")] public static extern bool EnumWindows(EnumProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern bool EnumChildWindows(IntPtr h, EnumProc cb, IntPtr lp);
  [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll")] public static extern int GetWindowText(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] public static extern IntPtr SendMessage(IntPtr h, uint msg, IntPtr wp, IntPtr lp);
  [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h, out RECT r);
  [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h, IntPtr hdc, uint flags);
  public struct RECT { public int Left, Top, Right, Bottom; }
  public delegate bool EnumProc(IntPtr h, IntPtr lp);
}
"@
[void][U]::SetProcessDPIAware()

$root = Split-Path -Parent $PSScriptRoot
$logDir = Join-Path $root "logs"
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$result = @{ status = ""; detail = ""; at = (Get-Date -Format "yyyy-MM-dd HH:mm:ss") }
function Save-Result([string]$status, [string]$detail) {
    $result.status = $status; $result.detail = $detail
    if ($OutFile) {
        $json = $result | ConvertTo-Json -Compress
        [System.IO.File]::WriteAllText($OutFile, $json, (New-Object System.Text.UTF8Encoding($false)))
    }
    Write-Output ("[uia] " + $status + " | " + $detail)
}

function Get-MiniMaxWindow {
    $pids = @(Get-Process -Name "MiniMax Code" -ErrorAction SilentlyContinue | ForEach-Object { [uint32]$_.Id })
    if (-not $pids) { return [IntPtr]::Zero }
    $script:best = [IntPtr]::Zero; $script:bestArea = 0
    $cb = [U+EnumProc]{
        param($h, $lp)
        if (-not [U]::IsWindowVisible($h)) { return $true }
        $p = [uint32]0
        [void][U]::GetWindowThreadProcessId($h, [ref]$p)
        if ($pids -notcontains $p) { return $true }
        $r = New-Object U+RECT
        [void][U]::GetWindowRect($h, [ref]$r)
        $area = ($r.Right - $r.Left) * ($r.Bottom - $r.Top)
        if ($area -gt $script:bestArea) { $script:bestArea = $area; $script:best = $h }
        return $true
    }
    [void][U]::EnumWindows($cb, [IntPtr]::Zero)
    return $script:best
}

function Enable-A11y([IntPtr]$hwnd) {
    $script:renderers = @()
    $cb = [U+EnumProc]{
        param($h, $lp)
        $sb = New-Object System.Text.StringBuilder 256
        [void][U]::GetClassName($h, $sb, 256)
        if ($sb.ToString() -like "*RenderWidgetHost*") { $script:renderers += $h }
        return $true
    }
    [void][U]::EnumChildWindows($hwnd, $cb, [IntPtr]::Zero)
    foreach ($rh in $script:renderers) {
        # WM_GETOBJECT(0x3D) + OBJID_CLIENT(-4)：触发 Chromium 打开无障碍树
        [void][U]::SendMessage($rh, 0x003D, [IntPtr]::Zero, [IntPtr](-4))
    }
    return $script:renderers.Count
}

function Get-SigninElements($rootEl) {
    $all = $rootEl.FindAll([System.Windows.Automation.TreeScope]::Descendants,
        [System.Windows.Automation.Condition]::TrueCondition)
    $buttons = @()
    $card = $false
    foreach ($el in $all) {
        try {
            $name = $el.Current.Name
            if (-not $name) { continue }
            if ($name -match '签到得|立即签到|签到领取' -and
                $el.Current.ControlType.ProgrammaticName -eq 'ControlType.Button') {
                $buttons += $el
            }
            if ($name -match '每日签到') { $card = $true }
        } catch { }
    }
    return @($buttons, $card, $all.Count)
}

function Get-Shot([IntPtr]$h, [string]$path) {
    try {
        $r = New-Object U+RECT
        [void][U]::GetWindowRect($h, [ref]$r)
        $bmp = New-Object System.Drawing.Bitmap ($r.Right - $r.Left), ($r.Bottom - $r.Top)
        $g = [System.Drawing.Graphics]::FromImage($bmp)
        $hdc = $g.GetHdc()
        [void][U]::PrintWindow($h, $hdc, 2)
        $g.ReleaseHdc($hdc); $g.Dispose()
        $bmp.Save($path, [System.Drawing.Imaging.ImageFormat]::Png)
        $bmp.Dispose()
    } catch { }
}

$hwnd = Get-MiniMaxWindow
if ($hwnd -eq [IntPtr]::Zero) { Save-Result "notfound" "MiniMax Code 没有可见窗口（未启动/最小化到托盘）"; exit 3 }
$renderers = Enable-A11y $hwnd
Start-Sleep -Milliseconds 1200
$rootEl = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
if (-not $rootEl) { Save-Result "notfound" "拿不到 UIA 根节点"; exit 2 }

$deadline = (Get-Date).AddSeconds($TimeoutSec)
$lastCount = 0
while ((Get-Date) -lt $deadline) {
    $items = Get-SigninElements $rootEl
    $buttons = @($items[0]); $card = $items[1]; $lastCount = $items[2]
    if ($buttons.Count -gt 0) { break }
    if (-not $card -and $lastCount -gt 50) { break }
    Start-Sleep -Milliseconds 800
}
$items = Get-SigninElements $rootEl
$buttons = @($items[0]); $card = $items[1]; $count = $items[2]

if ($buttons.Count -eq 0) {
    if (-not $card) {
        Save-Result "already" "界面没有签到卡片（今日已签或不在首页）；UIA 节点 $count"
        exit 0
    }
    Save-Result "notfound" "签到卡片在但没找到可点的领取按钮；UIA 节点 $count"
    exit 2
}

$btn = $buttons[0]
Get-Shot $hwnd (Join-Path $logDir "minimax_uia_before.png")
$invoked = $false
try {
    $pat = $btn.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
    $pat.Invoke()
    $invoked = $true
} catch {
    Save-Result "failed" ("InvokePattern 失败：" + $_.Exception.Message)
    exit 2
}

# 等按钮消失（最多 10s）
$gone = $false
$t0 = Get-Date
while (((Get-Date) - $t0).TotalSeconds -lt 10) {
    Start-Sleep -Milliseconds 700
    $after = Get-SigninElements $rootEl
    if (@($after[0]).Count -eq 0) { $gone = $true; break }
}
Get-Shot $hwnd (Join-Path $logDir "minimax_uia_after.png")
if ($gone) {
    Save-Result "claimed" ("按钮点击后消失，用时 " + [int]((Get-Date) - $t0).TotalSeconds + "s；renderers=$renderers")
    exit 0
}
Save-Result "failed" "点击后领取按钮仍在（可能未到账/网络失败）"
exit 2
