# -*- coding: utf-8 -*-
"""商汤小浣熊网页每日积分签到 —— 走「可见窗口 + 真实 SendInput」统一路径。

2026-12-21 重写。旧实现用 Playwright 的 page.click 点「领取积分」，被小浣熊的
aliyunCaptcha 判成自动化并弹滑块；captcha 检的是**输入来源**，同一个页面用
SendInput 点就不弹（当日网页端 8888→9188 实测，全程无滑块）。所以这里不再用
Playwright/CDP：可见 Edge 窗口 + UIA 只做定位 + 共享输入层
（agent_credit/visible_input.py → scripts/visible_input_lib.ps1）做真实点击。

机制（2026-12-11 起）：每日积分 00:00 发放到账户，但当天要**手动领取**才可用
（账户卡：「今日积分待领取」+「领取积分」按钮，24:00 前领取、领后 7 天有效）。
网页端领取按钮点下去可能弹滑块验证——出滑块一律停手交人工（SAFETY 红线）。

流程：
  1) 项目内持久 profile 打开可见 Edge 窗口（不带自动化开关、不开 CDP）
  2) 读页面正文/控件名确认登录态（未登录页只有「登录 / 注册登录」）
  3) 有「领取积分」按钮就 SendInput 点它；侧栏收起时先点「账户」把账户卡展开
  4) 用「待领取」消失 / 「已领取」/ 余额上涨 作为到账证据，打印 [granted] N

登录态：data/webprofiles/xiaohuanxiong/（cookie 由 Edge 自己保管，本脚本不读不导出
—— research/SAFETY.md 规则 1）。登录态失效时 exit 3 报 NEED_LOGIN，由 checkin 回落
到桌面客户端路线。

跑法：python scripts/web_claim_xiaohuanxiong.py
退出码：0=完成  2=待人工（没点成/明细没确认/出滑块）  3=未登录（转客户端兜底）
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agent_credit import visible_input  # noqa: E402

PROFILE = REPO / "data" / "webprofiles" / "xiaohuanxiong"
URL = "https://xiaohuanxiong.com/work/home?lang=zh"
TITLE = "小浣熊|xiaohuanxiong"
# 共享弹窗规则（单一事实源，与所有 PS1 签到脚本同一份）
POPUP_RULES = json.loads(Path(__file__).with_name("popup_rules.json").read_text(encoding="utf-8"))
# 只认浏览器窗口：桌面客户端也叫「商汤小浣熊」，标题完全一样，靠进程名区分
BROWSER_PROC = "msedge|chrome|quark|brave|vivaldi|firefox|360se|QQBrowser"
DAILY = 300
# 专用 profile 只保管小浣熊自己的登录 cookie：不加载主人日常浏览器的账号/同步/扩展。
LAUNCH_ARGS = [
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-sync",
    # msImplicitSignin：阻止 Windows 账户把 MSA 静默登回来（2026-12-21 实测，
    # 不关它重启后 account_info 会被重新写回；msEdgeIdentityIntegration 无效）。
    "--disable-features=msEdgeSync,msImplicitSignin",
]
EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]
LOGIN_HINT = re.compile(r"^(登录|注册/登录|立即登录)$")
BALANCE = re.compile(r"可用积分\s*[:：]?\s*([\d,]+)")
# 滑块只看「拖动」这一类明确文案。2026-12-30 实测：领到 300 之后页面上仍有
# 「安全验证」控件名（aliyunCaptcha 容器默认挂在 DOM 里），只看「安全验证」
# 会把一次成功领取判成 MANUAL。
SLIDER = re.compile(r"请完成安全验证|请按住滑块|拖动滑块|滑块验证")
PENDING = "待领取"
CLAIM_BTN = r"^领取积分$|^立即领取$|^领取$"
# 「积分页」入口（2026-12-30 实测：领取入口在资源用量/积分页，首页只剩侧栏账户卡）。
# 客户端与网页共用同一套页面：点侧栏「可用积分 N」进资源用量页，里面才有
# 「每日积分待领取 / 领取」。占位符「可用积分: —」也算入口（余额还没渲染完）。
POINTS_ENTRY = r"^可用积分\s*[:：]?\s*(?:[\d,]+|[—–-])\s*$"
CLAIMED = r"每日积分已领取|今日积分已领取|已领取"
# 打开页面前是否已经有同标题窗口；它是不是本自动化 profile 的窗口（命令行带
# --user-data-dir=<PROFILE>）。主人自己浏览器的同名窗口收尾绝不关。
_had_window = False
_had_window_ours = False


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def edge_exe() -> Path | None:
    for path in EDGE_PATHS:
        if path.is_file():
            return path
    return None


def open_page() -> subprocess.Popen | None:
    """在可见 Edge 窗口里打开页面；返回本次拉起的进程（复用已有窗口时为 None）。"""
    exe = edge_exe()
    if exe is None:
        log("未找到 msedge.exe，退回系统默认浏览器（同样是可见窗口，无自动化开关）")
        visible_input.open_url(URL)
        return None
    PROFILE.mkdir(parents=True, exist_ok=True)
    args = [str(exe), f"--user-data-dir={PROFILE}", "--new-window", "--window-size=1440,900",
            *LAUNCH_ARGS, URL]
    try:
        proc = subprocess.Popen(args, close_fds=True)
    except OSError as exc:
        log(f"启动 Edge 失败：{exc}")
        return None
    log(f"已在可见窗口打开网页（pid={proc.pid}）")
    return proc


def balance_of(text: str) -> int | None:
    m = BALANCE.search(text or "")
    if not m:
        return None
    digits = m.group(1).replace(",", "")
    return int(digits) if digits.isdigit() else None


def snapshot(label: str = "网页") -> tuple[str, list[str]]:
    ok, detail, payload = visible_input.read(
        process=BROWSER_PROC, title=TITLE, wait=45, label=label)
    if not ok:
        log(f"{label} 窗口不可用：{detail}")
        return "", []
    names = visible_input.element_names(payload)
    # Edge 的 Chromium 有时不实现文档 TextPattern（读出来是空串）：退回用控件名拼正文，
    # 账户卡/领取按钮/弹窗文案都在控件名里，够判定登录态与领取状态。
    text = visible_input.window_text(payload) or "\n".join(names)
    return text, names


def has(text: str, names: list[str], pattern: str) -> bool:
    return any(re.search(pattern, n) for n in names) or bool(re.search(pattern, text or ""))


def wait_for_page(timeout: int = 40) -> tuple[str, list[str]]:
    """等网页真正渲染出站点内容（窗口出现 ≠ 页面加载完）。

    只看标题会在「窗口已开、活动标签还是 about:blank」时误判，所以等页面上出现
    账户卡/领取入口/登录按钮这类站点标记。
    """
    marker = r"可用积分|当前方案|个人免费版|今日积分待领取|领取积分"
    deadline = time.time() + timeout
    while True:
        text, names = snapshot()
        if has(text, names, marker) or any(LOGIN_HINT.match(n.strip()) for n in names):
            return text, names
        if time.time() >= deadline:
            return text, names
        time.sleep(3)


def popup_marker(text: str, names: list[str]) -> str | None:
    """按共享规则找弹窗强标记；签到/活动控件词在 exclude 里排除。"""
    for n in names + [text or ""]:
        if not n:
            continue
        if any(re.search(ex, n) for ex in POPUP_RULES["exclude"]):
            continue
        if any(re.search(mk, n) for mk in POPUP_RULES["markers"]):
            return n.strip()
    return None


def dismiss_popups(text: str, names: list[str]) -> tuple[str, list[str]]:
    """关闭遮罩弹窗（共享规则：强标记 + 明确关闭控件），最多 2 轮。"""
    for _ in range(2):
        marker = popup_marker(text, names)
        if not marker:
            break
        close = None
        for word in POPUP_RULES["close_words"]:
            hit = next((n.strip() for n in names if n.strip() == word), None)
            if hit:
                close = hit
                break
        if not close:
            break
        log(f"弹窗检测：关闭「{marker}」via「{close}」")
        click(r"^" + re.escape(close) + r"$", r"领取|积分|账户|资源用量",
              expect_seconds=8, wait=8)
        text, names = snapshot()
    return text, names


def click(pattern: str, expect: str, expect_seconds: int = 15,
          wait: int = 20) -> tuple[bool, str, str]:
    """SendInput 点击一个控件，返回 (是否点成, 说明, 点击后的页面正文)。"""
    ok, detail, payload = visible_input.click(
        process=BROWSER_PROC, title=TITLE, name=pattern, expect=expect,
        wait=wait, expect_seconds=expect_seconds, label="xiaohuanxiong")
    return ok, detail, visible_input.window_text(payload)


def main() -> int:
    global _had_window, _had_window_ours
    # 先看有没有同标题窗口：有就复用，不再新开窗口。要新开就先清掉 profile 的会话
    # 恢复数据（2026-12-22，同 MonkeyCode：Edge 会恢复上次的旧标签越堆越多）。
    ok, _detail, payload = visible_input.read(
        process=BROWSER_PROC, title=TITLE, wait=1, label="网页")
    _had_window = ok
    _had_window_ours = False
    if ok:
        pid = visible_input.window_pid(payload)
        _had_window_ours = visible_input.process_belongs_to_profile(pid, PROFILE)
        log("检测到已打开的小浣熊窗口，直接复用（不再新开窗口/标签）"
            + ("（自动化 profile，收尾会关）" if _had_window_ours else "（不是自动化 profile，收尾保留）"))
    if _had_window:
        proc = None
    else:
        visible_input.clear_restore_session(PROFILE)
        proc = open_page()

    text, names = wait_for_page()
    if not text and not names:
        print("PANEL_FAIL: 打不开小浣熊网页窗口，人工检查", flush=True)
        _cleanup(proc)
        return 2
    text, names = dismiss_popups(text, names)

    # 登录态：账户卡（可用积分/当前方案）/ 领取入口在就是登录；只有登录按钮才算失效。
    # 注意别把浏览器自身的「用户配置 1 个人资料，请登录」当成页面状态——只认整串等于
    # 「登录 / 注册/登录」的站点按钮。
    if not has(text, names, r"可用积分|今日积分待领取|领取积分|当前方案|个人免费版"):
        hint = ("页面只有登录入口" if any(LOGIN_HINT.match(n.strip()) for n in names)
                else "没有登录态证据（页面正文为空=可能没渲染出来，2026-12-30 实测过这种空白窗口）")
        log(f"登录态失效：{hint}")
        print("NEED_LOGIN: 网页登录态失效或页面空白，转桌面客户端兜底", flush=True)
        _cleanup(proc)
        return 3
    log("登录态有效")
    before = balance_of(text)

    # 侧栏收起时账户卡只有一个「账户」按钮：先把它展开，再找领取按钮
    if not has(text, names, CLAIM_BTN) and not has(text, names, PENDING) \
            and any(re.match(r"^账户$", n.strip()) for n in names):
        log("账户卡收起，先点「账户」展开")
        click(r"^账户$", r"待领取|领取|积分", expect_seconds=8, wait=8)
        text, names = snapshot()

    # 2026-12-30：领取入口在积分页（资源用量），首页只剩侧栏账户卡。
    # 首页找不到入口时先点「可用积分 N」进积分页再看一次；进不去就如实放弃，
    # 绝不盲点（留住「没找到入口」这个结论，交给客户端兜底）。
    if not has(text, names, CLAIM_BTN) and not has(text, names, PENDING) \
            and not has(text, names, CLAIMED) and has(text, names, POINTS_ENTRY):
        log("首页没有领取入口，进积分页（点侧栏「可用积分」）")
        click(POINTS_ENTRY, r"资源用量|积分构成|每日积分|领取|待领取",
              expect_seconds=12, wait=12)
        text, names = snapshot()
        before = balance_of(text) if balance_of(text) is not None else before

    text, names = dismiss_popups(text, names)
    if has(text, names, CLAIM_BTN) or has(text, names, PENDING):
        log("发现「今日积分待领取」，用真实 SendInput 点「领取积分」")
        ok, detail, after_text = click(
            CLAIM_BTN, r"积分已到账|已领取|领取成功|安全验证|滑块|" + PENDING, expect_seconds=20)
        text, names = snapshot()
        after = balance_of(text)
        gained = (after - before) if (after is not None and before is not None) else None
        claimed = (not has(text, names, CLAIM_BTN)) and (not has(text, names, PENDING))
        succeeded = (claimed or (gained is not None and gained > 0)
                     or has(after_text or "", [], r"积分已到账|已领取|领取成功")
                     or has(text, names, r"积分已到账|已领取|领取成功"))
        # 先判成功、再判滑块：领到 300 后页面上仍可能挂着「安全验证」控件名
        # （2026-12-30 00:05 就是这样把一次成功领取误判成 MANUAL 的）。
        if succeeded:
            amount = gained if (gained is not None and gained > 0) else DAILY
            log(f"领取已确认：余额 {before} → {after}（+{amount}）")
            print(f"[granted] {amount}", flush=True)
            _cleanup(proc)
            return 0
        if SLIDER.search(after_text or "") or SLIDER.search(text):
            log("点击后弹出滑块安全验证：停手交人工（不模拟/不绕过验证）")
            print("MANUAL: 网页端弹出滑块安全验证，请人工拖动完成后重试；"
                  "本脚本不模拟/不绕过验证", flush=True)
            _cleanup(proc)
            return 2
        log(f"点击后仍未确认领取（{detail}）")
        print("PENDING: 已点「领取积分」但没确认到账，人工核对后 "
              f"credit record xiaohuanxiong claimed {DAILY}", flush=True)
        _cleanup(proc)
        return 2

    # 没有待领取标记 = 今日已领（领取按钮领完即消失）。但这是「否定证据」，
    # 必须同时看到账户卡才算数——页面没加载完/窗口已关时绝不能当已签到。
    if not has(text, names, r"当前方案|个人免费版|可用积分"):
        log("登录态在，但页面上认不出积分状态（可能未加载完或改版）")
        print("PENDING: 页面未呈现账户卡/积分状态，无法判定是否已领取；"
              f"人工核对后 credit record xiaohuanxiong claimed {DAILY}", flush=True)
        _cleanup(proc)
        return 2
    log("没有「今日积分待领取」标记：今日已领取")
    print(f"already: 今日已领取（余额 {before}）", flush=True)
    print(f"[granted] {DAILY}", flush=True)
    _cleanup(proc)
    return 0


def _cleanup(proc: subprocess.Popen | None) -> None:
    """收尾关掉窗口：无论签到成功还是失败，自动化窗口都不留在桌面。

    只关「本轮自己打开的」或「本自动化 profile 的残留」窗口；主人自己浏览器里
    的同标题窗口（命令行没有我们的 --user-data-dir）绝不关。Edge 会把启动参数
    转交给真正的浏览器进程（Popen 拿到的 pid 随即退出），所以按「窗口」收尾
    （CloseMainWindow，等同点关闭按钮），不按映像名批量杀进程。
    """
    del proc
    if _had_window and not _had_window_ours:
        log("打开前已有同标题窗口（不是自动化 profile 的窗口），保留不动")
        return
    # PowerShell 偶发启动失败（实测 rc=-1、无输出），重试一次即可
    for attempt in (1, 2):
        ok, detail = visible_input.close(process=BROWSER_PROC, title=TITLE, label="网页")
        if ok:
            return
        log(f"关闭窗口未生效（第 {attempt} 次）：{detail}")
        time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
