# 注册 agent-credit-ui-retry：每 60 分钟重试 pending/deferred 的签到账户。
# 与每日链互斥由 logs\checkin.lock + checkin 退出码 4 兜底；本任务本身
# MultipleInstances=IgnoreNew 防自我堆叠。幂等：重复运行用 -Force 覆盖。
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$ps = Join-Path $root "scripts\_ui_retry.ps1"

$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument ("-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"{0}`" -Unattended" -f $ps)
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) `
    -RepetitionInterval (New-TimeSpan -Hours 1) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
    -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 15)

Register-ScheduledTask -TaskName "agent-credit-ui-retry" `
    -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
Write-Host "registered agent-credit-ui-retry (hourly, from +5min)"
