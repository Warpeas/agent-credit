# agent-credit 项目长期约定

## 探索安全（最高优先级）
- 动客户端前先读 `research/SAFETY.md`（SSOT，改规则只改这处）。
- 禁止：解密登录态 / 内存注入取 token / CDP / 绕完整性 / 篡改本地数据 / 高频压测 / 绕验证码 / 循环重试。
- 允许：只读明文凭据调官方接口、只读二进制 i18n、客户端自身 UI 自动化、只读 GET 查余额与签到状态、问 Agent 自己。
- 预算：同端点 ≤2 次、候选端点 ≤10、单次 ≤20 工具调用；查不到写 unknown 别硬钻。

## 环境限制
- 沙箱直接拉 GUI 恒失败（Start-Process/Popen/os.startfile/ShellExecute 进程数=0）→ 唯一可行：非提权计划任务（RunLevel=Limited + LogonType=Interactive）。
- ⚠️ 拉客户端的任务跑完**不要 Unregister**（任务生命周期==应用生命周期）。`-UserId` 从 `[WindowsIdentity]::GetCurrent().Name` 推导。
- `schtasks.exe` 被拦 → 用 `Start/Stop/Unregister-ScheduledTask`（`Remove-ScheduledTask` 不存在）。
- PowerShell 工具：不许 Add-Type（Win32 用 Python ctypes）；结果不回显→写文件再 Read；避免 %VAR%；Bash 里调 powershell 被拒；wmic 已移除→`Get-CimInstance Win32_Process`；屏幕 3840x2160 DPI 缩放。
- 计划任务里 Python 崩了看不到 stderr → 脚本自己 try/except 落盘 traceback。
- 拉 GUI 标准写法：`scripts/_task_*.ps1`（`_task_trae.ps1 -ProcessName X [-WaitReady]`、`_task_lobsterai.ps1 -Mode claim|verify`、`_task_trae_claim.ps1`）。
- ⚠️ `Unregister-ScheduledTask` 沙箱里「拒绝访问」→ 同名任务残留，下次 Register 报「文件已存在」；但 Start-ScheduledTask 仍能启动旧任务（action 不更新，exe 路径变了会启动错路径）。别被这条报错误导成「客户端没拉起」。
- 同完整性原理：客户端由 Limited 任务拉起（中完整性），驱动脚本同完整性即可，**不需 UAC**。

## 影子桌面（2026-10-20 实测）
- 识别可全后台、点击不可：CreateDesktop("agent-credit") + CreateProcessW(lpDesktop) 冷启动 → PrintWindow(PW_RENDERFULLCONTENT) 截图 + WinRT OCR 正常（Trae 实测 587 色、60 词，`logs/poc_client_printwindow.png`）。用户零感知。
- SendInput 在影子桌面线程被拒(inserted=0)；跨桌面只有 PostMessage/SendMessage 可达。BitBlt(GetDC(NULL)) 恒黑。冷启动首帧空白 → 重试到 uniq>5 && std>3。
- **甲方案已拍板(10-21)**：启动后 MoveWindow 移屏外 → OCR/判据全后台 → 末次点击先 UIA Invoke，兜底移回+光标保存/瞬移/点击/复位 → 关闭前恢复 rect。spec: `doc/plan_a_offscreen_checkin.md`。
- P/Invoke 坑：NULL 字符串参数用 IntPtr.Zero；Marshal.SizeOf 传实例；子进程桌面用 lpDesktop 非 SetThreadDesktop(ERROR_BUSY 170)；WinRT 前 Add-Type System.Runtime.WindowsRuntime；PS 参数签名别用 [uint]/[ushort]。复跑 `scripts/_task_poc_desktop.ps1`。

## PowerShell 脚本 bug 类型
1. 单引号里 $ 不展开 → 一律 Join-Path。2. 函数定义必须在启动流程前。3. 补 P/Invoke 前核对 Add-Type 已声明。
4. ⚠️ ps1 必须 UTF-8 with BOM（否则 PS5.1 按 GBK 解析中文乱码）；抽取/重写后复查头三字节。
5. `if(){}else{}` 不能直接接管道（PS7 才行）→ 先攒数组再 Out-File。
6. Get-Content 读无 BOM UTF-8 按 GBK 解析 → 像乱码但文件是好的；用 Python 读原始字节确认。Write-Host 不进 pipeline。
7. ⚠️ **PS5.1 对哈希表数组，字符串属性名排序/度量全失败**（实测血案）：`Sort-Object -Property cx` 退化成不稳定排序；`Measure-Object -Property cy` 报找不到属性 + ErrorActionPreference=Stop 会炸脚本。对策：排序用 `@{Expression={$_.cx};Ascending=$true}`，求极值用显式 foreach。案例：qodercn Find-Username、minimax Find-AppWindow。回归 `scripts/test_username_anchor.py`。
8. 函数返回 1 元素数组在调用侧退化成标量 → 一律 `@(Func ...)` 包裹；`,$out | ConvertTo-Json` 多包一层 → 直接 `$out | ConvertTo-Json`。

## UI 自动化铁律
1. 别用绝对亮度阈值 → 相对行底色（众数分桶）+ 长度区间；扫描窗口别用「文字右边界+常量」推。
2. DPI 只认运行时查询(SetProcessDPIAware) 别读注册表。
3. 选窗三硬条件：可见 + class≠`Chrome_WidgetWin_0` + 标题非空，面积只作同级比较。
4. 反遮挡终判据：`WindowFromPoint(窗口中心)` 顶层祖先(GA_ROOT)==主窗口；不能比 pid（WebView2 在子进程）。GetForegroundWindow 不足以验证。
5. `claim_mode: ui` ≠ 有 UI 配方 → 回落前先过 `ui_claim.has_ui_route()`。
6. 坐标换算：Read 展示 PNG 缩到 1088 宽，scale=真实宽/1088，abs=窗口原点+缩略图坐标*scale。
7. OCR 会被广告文案劫持 → 锚点/按钮限左栏 x<600 且锚点≤12、按钮≤16 字。
8. 还原窗口 SetWindowPos 宽高可能被丢（11-13 实锤，Qoder 留 12x2076 一条缝）→ 读回校验 + 四步递进(SetWindowPos→SetWindowPlacement→屏内定尺寸再挪→夹进桌面)；W<600 或 H<400 当异常态处理。已落地 `scripts/ui_claim_qodercn.ps1`(Restore-OriginalRect)、`scripts/ui_claim_monkeycode.py`(restore_rect/sane_rect/_cleanup)。

## 客户端事实

### MiniMax Code
- Electron `%LOCALAPPDATA%\Programs\MiniMax Code\MiniMax Code.exe`；双窗口 `Chrome_WidgetWin_1` 真身 / `_0` 推广浮层。
- 额度（10-13 API panel 硬证据）：day1=800(+400)、2/3=400、4=1000、5/6=400、7=1000，周期 4400。以 `/signin/status` 的 panel.days 为准。
- ⚠️ bonus_points 已含在 points 里，实发=points，不要相加（曾多记 5024，余额 27648→22624 已修，备份 `data/_ledger_backup_20261024_before_mmbonus_fix.json`）。活动期服务端翻倍部分记在 bonus_points（10-24 day4=2024=1000+1024）。
- 官方口径(10-24 `agent.minimax.cn/docs/code/account/usage`)：每日 400，第 4/7 天 1000，周 4000，30 天有效可累积。
- 服务端真值(10-24)：`GET /minimax-cloud/api/v1/credit/details`（page_number/page_size/include_expired=true）→ {details,total_count}，含 credit_type(1购买2签到)/granted_amount/remaining_amount/consumed_amount/granted_at_ms/expire_at_ms。`vendor/minimax-auto-signin/credits.py` + catalog credits_command，看板 22624 估算→14286 真值。暴露台账漂移：漏记 8 笔早期签到(08-05..09-17)、漏记 09-24/25、漏记活动加成与扣减。
- 签到积分会被扣（M Plan 用尽后按到期倒序扣赠予积分，asar usage_resource_tooltip_rule3）。
- 有效期 30 天 confirmed（付费 1 年别混）。external `vendor/minimax-auto-signin/signin.py`，端点 `/signin/{status,claim}` 必带 `timezone_id=Asia/Shanghai`；token `~/.minimax/auth/prod/cn/mcode-public/auth.json` 明文，客户端一停就废。
- ⚠️ 不要开 OAuth2 自刷新（轮 token 无法同步 loginEpoch → 客户端退回未登录）。

### MonkeyCode
- Tauri(webview2) `%LOCALAPPDATA%\MonkeyCode\monkeycode-desktop.exe`；同 pid 另有 tray_icon_app 与桌宠窗 → 双重排除。
- `GET /users/wallet` 的 balance==签到积分；`/wallet/checkin` 的 checked_in 是幂等闸门必须在拉起前查（点完复核以接口为准，不过→pending 不入账）。
- external 直签永久不可行（10701+固定规格图形验证码）→ UI：左下「设置」→账号页→积分卡片下绿色「签到+100」；UI 路径无验证码。⚠️「设置」是 toggle，弹层残留时点它会关掉 → 先检测账号页绿色特征。
- 有效期 unknown；cookie 只在重连/重登时回写，掉登录=账号页积分卡片消失+external 全线 401。恢复现场：launched_by_us + try/finally + WM_CLOSE（超时才 Terminate，别 taskkill /IM）。

### LobsterAI
- Electron 双窗口同 MiniMax 构型。有效期 30 天可累积（asar i18n dailyCheckInValidityDays；台账 expires=granted+30天）。
- 签到走 client-activities（activityCode=`daily-check-in-evergreen-prod-20260814`）。11-06 客户端 2026.10.30 复核 slot=available，context claimedDays=46/claimedCredits=4600；台账 39 条(09-28..11-06 缺 10-24)。
- 11-06 修 external 静默失效：2026.10.30 的 app.asar payload 带 NUL 对齐前缀，旧 client_version 直接 json.loads 抛异常被吞→0.0.0→slot 空。已改 `lstrip(b"\x00")` + `JSONDecoder.raw_decode`。客户端升级后先跑 status 再判「无活动」。
- 判已领：新版 UI 直接显示「今日已领」+「奖励到账+100积分」；入口左下「我的」面板 / 右上「每日积分礼」chip。
- 11-06 打通积分明细：只读 `GET /api/user/credits-earned`（同 Bearer token）→ 逐条 credits/creditsUsed/creditsRemaining/status/earnedAt/expiresAt；`agent_credit/lobsterai_credits.py`(--line/--ledger) 接 catalog，看板升真值。旧「无余额端点」作废。external 脚本已修但主路线仍 UI。
- 启动体验(10-27 反馈)：总等网关启动；不知为何不能「不设工作空间」直接用；切工作空间也要重启网关，体感慢。
- ⚠️ 用户栏选择器不能只按空间挑（面板展开时左下同时有「退出登录」和「我的」）→ 用 Find-UserBar + Test-PanelOpen（10-08 曾点掉登录态）。

### Trae（10-09 官宣 Trae+TraeCode 合并为 TRAE，统一叫 Trae）
- 活的：`%LOCALAPPDATA%\Programs\Trae CN\Trae CN.exe` v3.4.2，主窗口标题 `Agent`；同 pid 另有 128×200 小窗 → 筛选要「可见+class+标题非空+面积最大」四条齐。两产品共用一个积分账户 → 台账只留 trae 一条；account id 不改。
- 日额度 100（09-30 起实测，原 150）。额度以实测为准：detail 的 `[granted] N` 上报，checkin.py 接 `_parse_granted`。
- 签到卡片常驻左侧栏底部三态互斥（10-13 实测）：未签「每日领100积分」+「升级会员，每日多领100积分」/按钮[签到][升级权益]；刚领「今日签到，已获得100积分。下次可在头像菜单中签到。」/[今日已签(3s)]；已签(稳定)整块换成会员推广「夺会员首月立减¥30…」/[立即升级]，页面再无签到字样。
- 判据优先级(10-13)：① 正则抓「已获得N积分」取实发(主) → ② 余额差 → ③ 文案兜底(daily_amount)。幂等闸门=入口词「每日领」消失+会员推广态出现。
- ⚠️ 账户条已无积分余额（新「0用户71294228173免费」，words 单字数组）→「读账户条余额看差额」作废(Find-Balance 恒 -1)，按 word 匹配「用户」锚点也失效，按整行文本定位。
- 链路：`_task_trae.ps1` 非提权任务拉起 + `_run_ps1` 同完整性点击。⚠️ 缺 Reset-WindowRect 会让冷启动窗口比桌面大、锚点挂屏外。
- ⏳ 待办：09-30 疑似漏记「月赠500」（仅单日差额证据），下次月赠到账用同分钟余额差复核。

### WorkBuddy（10-19 打通积分明细）
- external 签到照旧(vendor/workbuddy-auto-signin)。`credit credits workbuddy [--all|--json|--line]`，模块 `agent_credit/wb_credits.py`。
- 端点(app.asar 只读提取)：`/billing/meter/get-user-resource-summary`、`-free-packages`、`-paid-packages`——**不带 /v2**（签到端点 `/v2/billing/meter/...` 才带，带错 404）。`--line` 用 `/v2/billing/meter/checkin-activity-status` 的 today_checked_in。
- free/paid 的 PackageCodes 不能为空数组(400 required)：Ys=付费组 11 个 code；免费组=枚举其余 9 个 + `008`。
- 余量优先级(对齐 resolveResourceCapacity)：CapacityType=4 真余量在 `CycleCapacityRemainPrecise`；包级 CapacityRemainPrecise 是未扣减总量（曾把 500 当余量→已修，等式「有效 grant 剩余合计==summary TotalCredits」固化回归）。过期优先级 `DeductionEndTime→ExpiredTime→CycleEndTime`(epoch ms)。
- 有效期 30 天 measured→confirmed(44 条样本)。凭据复用签到机制，本模块不解密不落盘。
- 签到后对账(10-19)：checkin 末尾自动跑 credits_command(--ledger→ledger.sync_grants 逐条重建，source=sync；`credit sync` 手动；`AGENT_CREDIT_SKIP_SYNC=1` 可关)。实测本地 3900→真相 2717（虚高 1183）。套餐类 code 过期取 CycleEndTime。踩坑：独立 credit sync 自己 load 的账本必须自己 save。详情 `research/answers/workbuddy_credit_detail.md`；回归 `scripts/test_wb_credits.py` + `scripts/test_credit_sync.py`。

## 进度可观测性(10-11)
- `agent_credit/trace.py`：note() 带耗时戳、stream() 转发子进程、LogTailer 读提权 ps1 日志、wait_for() 心跳。落盘 `logs/checkin_YYYY-MM-DD.log`。
- ps1 侧 `ui_claim_{minimax,autoclaw,trae}.ps1` 顶部 Log() 写 `logs/ps1_<name>.log` + Write-Output；文件名对应 ui_claim.py:_ps1_log（LobsterAI 是 _lobsterai_log.txt）。
- `credit.py` 入口 reconfigure UTF-8 + 行缓冲；`register-daily-task.ps1` 命令带 -u；手动跑 `credit checkin --hold N`。

## 共享弹窗与形态（2027-01-01 拍板落地）
- 主人定调：**不加补漏跑兜底任务**（不注册 `agent-credit-ui-retry`），只把 0 点那一条任务本身做扎实。
- 弹窗规则单一事实源 `scripts/popup_rules.json`（markers / close_words / exclude），PS 侧 `scripts/common_popup.ps1` 的 `Find-PopupOverlay`/`Find-PopupMarker`，Python 侧 `web_claim_xiaohuanxiong.py` / `autoclaw_credits_ui_capture2.py` 直接读 JSON；回归 `scripts/test_popup_rules.py`。判据必须「强标记 + 明确关闭控件」，排除活动/签到控件与窗口系统关闭按钮；绝不模拟/绕过验证码。
- Trae 形态自动切换：`ui_claim_trae.ps1` 的 `Get-TraeForm` 区分 ide/agent/welcome/update；IDE 态由 `Invoke-IdeToAgentSwitch` 点右上「Agent ↗」（$RE_AGENT_BTN）并处理「是否信任这些文件夹」，返回 status=switch 让外层重枚举窗口（上限 2 次）。根因：12-31 00:07 `trae_credit_sync` 的 `launched_with_repo_folder` 把客户端冷启动态改成 IDE 窗；回归 `scripts/test_trae_states.py` 含形态/按钮/信任弹窗样本。
- LobsterAI：脚本判 ok 也必须过 `_lobsterai_already_today()` 服务端明细复核；chip 分支按钮筛选用 `Test-ClaimText` 黑名单（排除「立即解锁」等 promo）。

## 工程约定
- 入库：项目资产入库；一次性改写脚本用完即删；运行期产物(账本/日志/截图) .gitignore；`.workbuddy/memory/*.md` 入库。
- 提交前：凭据扫描 `scripts/test_leak_check.py`、检查生产脚本没 import `_` 草稿、审计残留；每次会话变更独立 commit。
- **UI 判据必须有回归测试**（判据失效是静默的）：`scripts/ui_claim_trae.ps1` 判据正则集中顶部($RE_*)，`scripts/test_trae_states.py` 从源码抠正则跑三态样本。新写 UI 判据照此模式。
- 调试不动账本 data/ledger.json；改前备份。「已发布/已推送」必须复核(git branch -a / API)。
- 沙箱推 GitHub：github.com CONNECT 被代理拦，api.github.com 直连；**不维护推送脚本，主人自己 push**。
