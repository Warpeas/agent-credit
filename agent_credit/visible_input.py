"""可见窗口 + 真实 SendInput：签到统一路径的 Python 入口。

网页端（scripts/web_claim_*.py）与客户端（scripts/ui_claim_*.ps1）都走同一份点击实现：
UIA 只负责**定位**控件矩形，点击一律 SendInput（真实输入队列）+ 拟人轨迹。
原因：小浣熊的 aliyunCaptcha 检的是输入来源，Playwright/CDP 的 page.click 与
Electron 的 InvokePattern 都会被判成自动化并弹滑块；真窗口 + SendInput 通过
（2026-12-21 网页端 8888→9188 实测，全程无滑块）。

这里**不保留**任何程序化点击（page.click / DOM click / InvokePattern 兜点击），
也不再纠窗口到屏外（历史屏外路线已禁止）；窗口若在屏外，共享层会把它挪回主屏。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import trace
from .paths import LOG_DIR

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "visible_click.ps1"
PS = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden"]


def _read_json_file(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _last_json(out: str) -> dict[str, Any]:
    for line in reversed((out or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                return payload
    return {}


def run(
    action: str,
    *,
    process: str = "",
    title: str = "",
    name: str = "",
    expect: str = "",
    wait: int = 30,
    expect_seconds: int = 20,
    label: str = "visible",
    method: str = "",
    methods: list[str] | None = None,
) -> dict[str, Any]:
    """跑一次共享层动作（text / click / find / raise / close），返回结果字典。

    返回的 status：ok / notfound / blocked / pending / failed。
    `text` 是窗口正文（UIA TextPattern），`names` 是可见控件名，`element` 是点击目标。
    `method` 指定点击方式（sendinput / mouse_event / uia-invoke / dispatch）；
    `methods` 给 dispatch 用（按序尝试），不传就用共享层默认顺序。
    """
    if not SCRIPT.is_file():
        return {"status": "failed", "detail": f"缺少 {SCRIPT}"}
    cmd = PS + [
        "-File", str(SCRIPT),
        "-Action", action,
        "-WaitSeconds", str(int(wait)),
        "-ExpectSeconds", str(int(expect_seconds)),
    ]
    if method:
        cmd += ["-Method", method]
    if methods:
        cmd += ["-Methods", ",".join(str(m) for m in methods)]
    if process:
        cmd += ["-ProcessMatch", process]
    if title:
        cmd += ["-WindowTitle", title]
    if name:
        cmd += ["-NamePattern", name]
    if expect:
        cmd += ["-ExpectRegex", expect]
    # 结果走文件：窗口正文可能上万字，别整段灌进签到日志
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        out_path = LOG_DIR / ("visible_%s.json" % re.sub(r"[^0-9A-Za-z_.-]", "_", label))
        out_path.unlink(missing_ok=True)
    except OSError:
        out_path = None
    if out_path is not None:
        cmd += ["-OutFile", str(out_path)]
    # 窗口等待 + 点击轨迹/停顿 + 等反馈，再留 60s 余量
    timeout = int(wait) + int(expect_seconds) + 60
    rc, out = trace.stream(cmd, label=label, timeout=timeout, cwd=str(ROOT))
    payload = _read_json_file(out_path) if out_path is not None else {}
    if not payload:
        payload = _last_json(out)
    if not payload:
        tail = (out or "").strip().splitlines()
        return {
            "status": "failed",
            "detail": "共享层没有返回结果" + (f"：{tail[-1][:200]}" if tail else f"（rc={rc}）"),
        }
    return payload


def click(
    *,
    process: str = "",
    title: str = "",
    name: str,
    expect: str = "",
    wait: int = 30,
    expect_seconds: int = 20,
    label: str = "visible",
    method: str = "sendinput",
) -> tuple[bool, str, dict[str, Any]]:
    """定位控件并点击（默认 SendInput）。返回 (是否点成, 说明, 原始结果)。

    method 可换 sendinput / mouse_event / uia-invoke / dispatch；签到流程保持默认
    sendinput 不变，需要「点不动就换一种」的调用方用 agent_credit.click_strategies。
    """
    payload = run("click", process=process, title=title, name=name, expect=expect,
                  wait=wait, expect_seconds=expect_seconds, label=label, method=method)
    status = str(payload.get("status") or "")
    detail = str(payload.get("detail") or status)
    return status == "ok", detail, payload


def read(
    *,
    process: str = "",
    title: str = "",
    wait: int = 30,
    label: str = "visible",
) -> tuple[bool, str, dict[str, Any]]:
    """读可见窗口正文与控件名。返回 (是否读到, 说明, 原始结果)。"""
    payload = run("text", process=process, title=title, wait=wait, label=label)
    status = str(payload.get("status") or "")
    detail = str(payload.get("detail") or status)
    return status == "ok", detail, payload


def window_text(payload: dict[str, Any]) -> str:
    """结果里的窗口正文（没有就是空串）。"""
    return str(payload.get("text") or "")


def element_names(payload: dict[str, Any]) -> list[str]:
    names = payload.get("names")
    if isinstance(names, list):
        return [str(n) for n in names if str(n).strip()]
    return []


def open_url(url: str, *, label: str = "visible") -> bool:
    """用主人自己的浏览器打开页面（可见窗口，不带任何自动化开关）。

    刻意不用 Playwright 起浏览器：playwright 的 Chromium 会带
    --enable-automation / navigator.webdriver，登录态与被识别风险都跟主人日常
    浏览器不是一回事。这里只做「人打开网页」这一步，后续定位与点击交给共享层。
    """
    trace.note(f"打开网页（默认浏览器，可见窗口）：{url}", label=label)
    try:
        os.startfile(url)  # noqa: S606 - Windows ShellExecute，等价于双击链接
        return True
    except OSError as exc:
        trace.note(f"打开网页失败：{exc}", label=label)
        return False


def close(
    *,
    process: str = "",
    title: str = "",
    wait: int = 3,
    label: str = "visible",
) -> tuple[bool, str]:
    """关闭本次自己打开的可见窗口（.NET CloseMainWindow，等同点窗口关闭按钮）。

    Edge 会把启动参数转交给真正的浏览器进程（Popen 拿到的 pid 随即退出），所以收尾
    按「窗口」而不是按启动 pid 来做；调用方必须先确认这个窗口是本轮打开的。
    共享层会在发送关闭请求后再复查窗口是否真的消失（多标签确认框会点「全部关闭」），
    所以这里的 ok 才真的表示「窗口已经关掉了」。
    """
    payload = run("close", process=process, title=title, wait=wait, label=label)
    status = str(payload.get("status") or "")
    detail = str(payload.get("detail") or status)
    return status == "ok", detail


def window_pid(payload: dict[str, Any] | None) -> int:
    """visible_click 结果里抓到的窗口 pid（没抓到 = 0）。"""
    if not isinstance(payload, dict):
        return 0
    win = payload.get("window")
    if isinstance(win, dict):
        try:
            return int(win.get("pid") or 0)
        except (TypeError, ValueError):
            return 0
    return 0


def process_belongs_to_profile(pid: int, profile: Path) -> bool:
    """pid 的命令行是否带 --user-data-dir=<profile>（= 本自动化 profile 的窗口）。

    同名标题的窗口既可能是自动化 profile 的残留，也可能是主人自己的浏览器：
    只有命令行带我们的 profile 路径才算「自己的窗口」，失败也照常收尾。
    """
    if not pid:
        return False
    script = ("(Get-CimInstance Win32_Process -Filter 'ProcessId=%d').CommandLine" % int(pid))
    try:
        out = subprocess.check_output(
            PS + ["-NonInteractive", "-Command", script],
            stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
            errors="replace", timeout=20)
    except (subprocess.SubprocessError, OSError, ValueError):
        return False
    cmdline = (out or "").strip().lower().replace("/", "\\")
    needle = str(profile).lower().replace("/", "\\")
    return bool(cmdline) and needle in cmdline


def clear_restore_session(profile: Path) -> None:
    """清掉自动化 profile 里 Edge 的「恢复上次会话」数据。

    2026-12-22：MonkeyCode 的 Edge profile 会恢复上次没正常关掉的标签页（会话
    event_log 里 tab_count 逐次 4→5→6→7→9→10）。每轮再 --new-window 加一个，
    窗口里的 MonkeyCode 标签越来越多。每次启动前把会话恢复目录删掉，就从
    一个干净的单标签窗口开始。
    """
    removed = 0
    for rel in (Path("Default") / "Sessions", Path("Default") / "Sessions_Encrypted"):
        target = profile / rel
        try:
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
                removed += 1
        except OSError:
            pass
    # 旧版 Chromium 的四个会话文件（新版本不用，顺手也清掉）
    for rel in ("Current Session", "Last Session", "Current Tabs", "Last Tabs"):
        for base in (profile, profile / "Default"):
            try:
                (base / rel).unlink(missing_ok=True)
            except OSError:
                pass
    if removed:
        trace.note(f"已清掉会话恢复数据（{removed} 个目录）：{profile}", label="visible")

