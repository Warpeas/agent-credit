# -*- coding: utf-8 -*-
"""MonkeyCode 网页端每日签到 —— 走「可见窗口 + 真实 SendInput」统一路径。

2026-12-21 重写：不再用 Playwright 的 page.click。签到按钮的点击与「积分前后」
读取都走共享输入层（agent_credit/visible_input.py → scripts/visible_input_lib.ps1）：
可见 Edge 窗口 + UIA 只做定位 + SendInput 真实点击。

机制（实测 2026-11-16）：登录 monkeycode-ai.com → 控制台左侧栏「签到领积分 +100」
菜单按钮，点击即签到成功（无弹窗、无验证码），积分立即 +100，签到菜单项随即消失
（天然幂等）。

登录态：data/webprofiles/monkeycode/（Edge 自己保管 cookie，本脚本不读不导出——
research/SAFETY.md 规则 1）。登录态失效 exit 3 报 NEED_LOGIN，由 checkin 回落到
本机桌面客户端 UIA 路线。

跑法：python scripts/web_claim_monkeycode.py
退出码：0=完成  2=待人工（签到没确认生效）  3=未登录（转客户端兜底）
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agent_credit import visible_input  # noqa: E402

PROFILE = REPO / "data" / "webprofiles" / "monkeycode"
URL = "https://monkeycode-ai.com/console/tasks"
TITLE = "monkeycode|MonkeyCode"
# 只认浏览器窗口（桌面客户端也在本机跑，靠进程名区分）
BROWSER_PROC = "msedge|chrome|quark|brave|vivaldi|firefox|360se|QQBrowser"
DAILY = 100
LAUNCH_ARGS = [
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-extensions",
    "--disable-sync",
    # msImplicitSignin：阻止 Windows 账户在启动时把 MSA 静默登回来（2026-12-21
    # 实测，不关它 account_info 会被重新写回；msEdgeIdentityIntegration 是无效名）。
    "--disable-features=TrackingPrevention,msEdgeSync,msImplicitSignin",
    "--disable-blink-features=AutomationControlled",
]
EDGE_PATHS = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]
CLAIM_BTN = r"^签到领积分"
LOGIN_HINT = re.compile(r"^(登录|立即登录|Sign in)$")
# 页面上的「基础会员 N」：余额上四位数后显示 2,977 / 3,077，千分位要整段吃进来
POINTS = re.compile(r"基础会员\s*([\d,]+)")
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
    log(f"已在可见窗口打开控制台（pid={proc.pid}）")
    return proc


def parse_points(text: str) -> int | None:
    m = POINTS.search(text or "")
    if not m:
        return None
    digits = m.group(1).replace(",", "")
    return int(digits) if digits.isdigit() else None


def snapshot(label: str = "monkeycode") -> tuple[str, list[str]]:
    ok, detail, payload = visible_input.read(
        process=BROWSER_PROC, title=TITLE, wait=45, label=label)
    if not ok:
        log(f"窗口不可用：{detail}")
        return "", []
    names = visible_input.element_names(payload)
    text = visible_input.window_text(payload) or "\n".join(names)
    return text, names


def has(text: str, names: list[str], pattern: str) -> bool:
    return any(re.search(pattern, n) for n in names) or bool(re.search(pattern, text or ""))


def wait_for_page(timeout: int = 40) -> tuple[str, list[str]]:
    """等控制台真正渲染出来（窗口出现 ≠ 页面加载完），否则会把未加载当成未登录。"""
    marker = r"基础会员|签到领积分"
    deadline = time.time() + timeout
    while True:
        text, names = snapshot()
        if has(text, names, marker) or any(LOGIN_HINT.match(n.strip()) for n in names):
            return text, names
        if time.time() >= deadline:
            return text, names
        time.sleep(3)


def close_subscribe_popup(text: str, names: list[str]) -> None:
    """首次进入常有「订阅重要通知」弹窗挡住整页，点 Close 关掉（同样是真实点击）。"""
    if "订阅重要通知" not in (text or ""):
        return
    for pattern in (r"^Close$", r"^关闭$"):
        ok, detail, _ = visible_input.click(
            process=BROWSER_PROC, title=TITLE, name=pattern,
            wait=6, expect_seconds=2, label="monkeycode")
        if ok:
            log("已关闭订阅弹窗")
            time.sleep(1.5)
            return


def main() -> int:
    global _had_window, _had_window_ours
    # 先看有没有同标题窗口：有就复用，不再新开窗口/标签。
    # 2026-12-22：MonkeyCode 的 profile 会恢复上次的标签（会话 event_log 里 tab_count
    # 一路 4→5→6→7→9→10），每轮再 --new-window 加一个就越堆越多。现在：
    #   * 已有窗口 → 复用，不开新窗口；
    #   * 要新开 → 先清掉会话恢复数据，从一个干净的单标签窗口开始；
    #   * 归属判断按 profile 命令行：本 profile 的残留（含上一轮失败的）失败也照常收尾。
    ok, _detail, payload = visible_input.read(
        process=BROWSER_PROC, title=TITLE, wait=1, label="monkeycode")
    _had_window = ok
    _had_window_ours = False
    if ok:
        pid = visible_input.window_pid(payload)
        _had_window_ours = visible_input.process_belongs_to_profile(pid, PROFILE)
        log("检测到已打开的 MonkeyCode 窗口，直接复用（不再新开窗口/标签）"
            + ("（自动化 profile，收尾会关）" if _had_window_ours else "（不是自动化 profile，收尾保留）"))
    if _had_window:
        proc = None
    else:
        visible_input.clear_restore_session(PROFILE)
        proc = open_page()

    text, names = wait_for_page()
    if not text and not names:
        print("PENDING: 打不开 MonkeyCode 网页窗口，人工检查", flush=True)
        _cleanup(proc)
        return 2

    close_subscribe_popup(text, names)
    text, names = snapshot()

    logged_in = "基础会员" in (text or "") or has(text, names, CLAIM_BTN)
    if not logged_in:
        hint = "被重定向到登录页" if has(text, names, LOGIN_HINT.pattern) else "没有登录态证据"
        log(f"登录态失效：{hint}")
        print("NEED_LOGIN: 网页登录态失效", flush=True)
        _cleanup(proc)
        return 3

    before = parse_points(text)
    log(f"登录态有效，当前积分 {before}")

    if not has(text, names, CLAIM_BTN):
        # 侧栏签到入口消失 = 今日已签（领完即隐，天然幂等）
        log("侧栏无「签到领积分」入口——今日已签")
        print(f"already: 今日已签（签到入口未出现，当前积分 {before}）", flush=True)
        print(f"[granted] {DAILY}", flush=True)
        _cleanup(proc)
        return 0

    log("用真实 SendInput 点「签到领积分」")
    ok, detail, _ = visible_input.click(
        process=BROWSER_PROC, title=TITLE, name=CLAIM_BTN,
        wait=15, expect_seconds=2, label="monkeycode")
    if not ok:
        log(f"点击没成：{detail}")

    # 签到是服务端立即生效：等入口消失 + 积分变化
    deadline = time.time() + 20
    after, gained = before, None
    entry_gone = False
    while time.time() < deadline:
        time.sleep(2)
        text, names = snapshot()
        after = parse_points(text)
        entry_gone = not has(text, names, CLAIM_BTN)
        if after is not None and before is not None:
            gained = after - before
        if entry_gone and (gained is None or gained > 0):
            break

    log(f"点击后积分 {before} -> {after}（差 {gained}），入口消失={entry_gone}")
    if entry_gone and gained is not None and gained > 0:
        print(f"[granted] {gained}", flush=True)
        _cleanup(proc)
        return 0
    if entry_gone:
        print(f"[granted] {DAILY}", flush=True)
        _cleanup(proc)
        return 0
    print("PENDING: 签到未确认生效（入口仍在或积分异常），人工核对后 "
          f"credit record monkeycode_credit claimed {DAILY}", flush=True)
    _cleanup(proc)
    return 2


def _cleanup(proc: subprocess.Popen | None) -> None:
    """收尾关掉窗口：无论签到成功还是失败，自动化窗口都不留在桌面。

    只关「本轮自己打开的」或「本自动化 profile 的残留」窗口；主人自己浏览器里
    的同标题窗口（命令行没有我们的 --user-data-dir）绝不关。
    """
    del proc
    if _had_window and not _had_window_ours:
        log("打开前已有同标题窗口（不是自动化 profile 的窗口），保留不动")
        return
    for attempt in (1, 2):
        ok, detail = visible_input.close(process=BROWSER_PROC, title=TITLE, label="monkeycode")
        if ok:
            return
        log(f"关闭窗口未生效（第 {attempt} 次）：{detail}")
        time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
