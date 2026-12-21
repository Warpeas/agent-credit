# 点击方式：谁会被验证码识别，坐标和前台有哪些坑

2026-12-21 整理。结论来自签到这条线上真跑出来的结果，不是推测；推测的地方都标了「未实测」。

## 一句话结论

**验证码（aliyunCaptcha）检的是「输入来源」，不是坐标。** 只要点击不是从输入队列
（SendInput / mouse_event 这类内核级注入）进来的，哪怕点的是同一个像素、同一时刻，
也会被判自动化并弹滑块。

| 方式 | 实现 | 过 aliyunCaptcha | 实测证据 | 依赖 |
|---|---|---|---|---|
| SendInput + 可见窗口 | `Invoke-ClickBySendInput` | **能过** | 2026-12-21 网页端 8888→9188，全程无滑块；客户端领取同样无滑块 | 窗口必须可见、能被抢到前台 |
| mouse_event（老 API） | `Invoke-ClickByMouseEvent` | 同为内核级注入，**大概率同样能过**（未对着验证码实测） | 2026-12-21 对 WinForms 目标验证过移动/按下/抬起都生效 | 同上 |
| UIA InvokePattern | `Invoke-ClickByUiaPattern` | **会被识别** | 小浣熊 Electron 客户端程序化 Invoke 触发滑块；今日本机对 WinForms 按钮能正常触发 | 控件支持 InvokePattern；不需要前台 |
| CDP / Playwright `page.click` | `CdpStrategy`（Python） | **会被识别** | 改造前的网页签到脚本就是这么点的，滑块常驻 | 需要 `--enable-automation`，`navigator.webdriver=true` |
| DOM click（`element.click()`） | 同 CDP 一类 | **会被识别** | 同上（事件 `isTrusted=false`） | 需要脚本注入 |

推论（未实测）：任何「事件合成」路线（CDP、注入 JS、UIA 程序化、WinAppDriver）
都难逃这一类判定，因为差别不在坐标而在事件源。

## 什么时候用哪种

统一入口：`scripts/visible_click.ps1 -Method sendinput|mouse_event|uia-invoke|dispatch`
（Python 侧 `agent_credit/visible_input.click(..., method=...)`、
`agent_credit/click_strategies.py` 的 `ClickDispatcher`）。

调度器默认顺序 `sendinput → mouse_event → uia-invoke → cdp`，理由是每种失败原因不同：

1. `sendinput` 失败通常是「抢不到前台 / 落点被挡住」；
2. `mouse_event` 同一个原因也会失败，但它能顶掉「SendInput 被钩子或安全软件过滤」这一种；
3. `uia-invoke` 不需要前台也不需要坐标，专门兜「窗口根本抢不到前台」；
4. `cdp` 只在有 Playwright page 时可用，放在最后——它最容易被风控盯上。

签到流程**不**走调度器：`web_claim_*.py` 与 `ui_claim_xiaohuanxiong.ps1` 固定只用
SendInput，行为与改造前一致；调度器是给「点不动就换一种」的其它场景复用的。

## UIA 定位的坐标坑

1. **DPI**：UIA 返回的 `BoundingRectangle` 是物理像素。进程不声明 DPI 感知
   （`SetProcessDPIAware`）时，自己算出来的逻辑坐标和 SendInput 的绝对坐标不是同一套，
   在 250% 缩放的机器上能偏出半个屏幕。
2. **多显示器归一化**：SendInput 的绝对坐标是 0..65535 相对**虚拟桌面**
   （`SM_XVIRTUALSCREEN` 等 4 个指标），不是相对主屏。本机虚拟桌面 3840×2160、
   主屏逻辑 1536×864（250%），只按主屏算会在副屏上整体偏移。
3. **滚动区矩形会跑到视口外**：网页长文档里 `FindAll` 能拿到 y=7305 这种早已滚出窗口的
   元素，矩形是真实存在但不可见。**必须**用窗口矩形裁剪（`Test-ElementInWindow`），
   裁不掉就放弃，不能「反正有坐标就点」。
4. **零尺寸矩形**：宽或高小于 4px 的元素（隐藏占位、图标容器）不能点。
5. **窗口在屏外或最小化**：`-80000,-80000` 是真实会出现的（用 `SW_HIDE` 启动的进程里
   再 `Form.Show()` 就可能落到这里）。共享层统一把它挪回主屏工作区，**绝不停放屏外**。
6. **Chromium/Electron 默认不暴露 DOM**：要先给渲染子窗发 `WM_GETOBJECT(0x3D)` +
   `OBJID_CLIENT(-4)` 打开无障碍树；读整页正文只能靠 Document 控件的 `TextPattern`，
   按钮文字不一定出现在正文里，判定要同时用 `names`。
7. **Electron 多顶层窗口**：领取弹窗常常是独立顶层窗口，在主窗口的树里搜不到；
   要按进程把所有顶层窗口都扫一遍。
8. **同名元素**：按控件类型顺序（Button→Hyperlink→Text→Custom→Pane→ListItem）取第一个
   匹配且 `IsEnabled` 的；页面懒渲染，找不到要重试并每轮重开无障碍树。
9. **PowerShell 脚本编码**：带中文注释的 `.ps1` 必须是 UTF-8 **带 BOM**。Windows
   PowerShell 5.1 会按 ANSI 读无 BOM 文件，中文注释的字节可能被解成引号/反引号，
   直接 `ParseError: Unexpected token ')'`（本次实测踩到）。

## 前台激活怎么复核

`SetForegroundWindow` **返回 true 不代表到了前台**——隐藏进程调用时会被前台锁挡掉，
返回值仍是 true，随后第一次点击只起「激活窗口」作用，按钮根本没按到（客户端实测）。

所以激活按三步做，最后**必须复核**：

1. `AttachThreadInput(本线程, 前台线程/目标线程)` 先把输入队列挂到一起；
2. 敲一下无副作用的 `Shift`（`keybd_event` 按下+抬起），让本进程成为「最后输入来源」，
   拿到前台权限；
3. `ShowWindow(SW_RESTORE)` → `SwitchToThisWindow` → `BringWindowToTop` →
   `SetForegroundWindow` → `SetFocus`，然后 `detach` 回去；
4. `GetForegroundWindow() == 目标 hwnd` 才算成功，**不成功就不点**。

点击落点前还要再复核一次「这个坐标上是不是我们的窗口」：`WindowFromPoint` 命中的窗口
与目标**同进程**也算在顶（Chromium/Electron 命中的是同进程的 `Chrome Legacy Window`），
或者 `GetAncestor(hit, GA_ROOT) == 目标`。实测有一次目标窗口被一个控制台窗口盖住，
`WindowFromPoint` 不是目标窗 → 放弃点击，比盲点后去猜「为什么没反应」好得多。

## 新增一种点击方式

- PowerShell：在 `scripts/visible_input_lib.ps1` 加 `Invoke-ClickByXxx($el, [IntPtr]$hwnd)`，
  返回 `$true/$false`；再到 `Invoke-ClickDispatch` 的 `if/elseif` 里挂上名字。
- Python：继承 `agent_credit/click_strategies.Strategy`，实现 `name` / `available()` /
  `click(target)`，塞进 `ClickDispatcher([...])` 即可，顺序由 `order` 决定。

## 红线

共享层只做「移动 / 按下 / 抬起 / 置前 / 窗口挪回屏内」。**不模拟、不绕过滑块验证**：
一旦界面上出现滑块/安全验证，脚本停手报 `MANUAL`，交给人。也不把任何窗口停到屏外。
