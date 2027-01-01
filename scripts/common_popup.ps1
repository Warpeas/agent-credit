# 共享弹窗检测规则（单一事实源：popup_rules.json）。
# 各签到脚本 dot-source 本文件后，用自己已有的 Click-At / Invoke-Element 执行关闭，
# 绝不在本文件里直接点击，避免跨脚本的输入层差异。
# 用法：. (Join-Path $PSScriptRoot 'common_popup.ps1')
#       $p = Find-PopupOverlay $lines $winW $winH
#       if ($p) { Click-At ([int]$p.Close.x + [int]($p.Close.w/2)) ([int]$p.Close.y + [int]($p.Close.h/2)) }

function Get-PopupRules {
    if (-not $script:PopupRulesCache) {
        $path = Join-Path $PSScriptRoot 'popup_rules.json'
        $txt = [System.IO.File]::ReadAllText($path, [System.Text.Encoding]::UTF8)
        $script:PopupRulesCache = $txt | ConvertFrom-Json
    }
    return $script:PopupRulesCache
}

function Find-PopupMarker($lines) {
    $rules = Get-PopupRules
    foreach ($l in @($lines)) {
        if (-not $l -or -not $l.text) { continue }
        $t = [string]$l.text
        $skip = $false
        foreach ($ex in $rules.exclude) { if ($t -match $ex) { $skip = $true; break } }
        if ($skip) { continue }
        foreach ($mk in $rules.markers) { if ($t -match $mk) { return $l } }
    }
    return $null
}

# 同时要求「弹窗强标记」和「明确关闭控件」才返回，避免把普通侧栏推广当成弹窗误点。
# 行对象可用 @{ text; x; y; w; h } 或带同名属性的 pscustomobject；x/y 缺省 -1 时
# 跳过几何过滤（供 UIA 控件名列表调用）。
function Find-PopupOverlay($lines, [int]$WinW = 0, [int]$WinH = 0) {
    $marker = Find-PopupMarker $lines
    if (-not $marker) { return $null }
    $rules = Get-PopupRules
    $close = $null
    $bestScore = 2147483647
    $my = [int]$marker.y
    foreach ($l in @($lines)) {
        if (-not $l -or -not $l.text) { continue }
        $t = ([string]$l.text).Trim()
        $kind = ''
        foreach ($cw in $rules.close_words) { if ($t -eq $cw) { $kind = $cw; break } }
        if (-not $kind) { continue }
        $x = [int]$l.x; $y = [int]$l.y
        if ($WinW -gt 0 -and $WinH -gt 0 -and $x -ge 0 -and $y -ge 0) {
            # 窗口右上角的系统关闭按钮绝不能当弹窗 X 点掉客户端。
            if ($x -gt [int]($WinW * 0.95) -and $y -lt [int]($WinH * 0.05)) { continue }
            if ($kind -eq '×' -or $kind -eq '✕') {
                if ($x -lt [int]($WinW * 0.45) -or $y -lt [int]($WinH * 0.03)) { continue }
                if ($my -ge 0 -and $y -gt ($my + 150)) { continue }
            }
        }
        $score = if ($my -ge 0 -and $y -ge 0) { [Math]::Abs($y - $my) } else { 0 }
        if (-not $close -or $score -lt $bestScore) {
            $close = @{ Line = $l; Kind = $kind }
            $bestScore = $score
        }
    }
    if (-not $close) { return $null }
    return @{ Marker = $marker; Close = $close.Line; Kind = $close.Kind }
}
