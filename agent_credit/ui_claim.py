from __future__ import annotations

import ctypes
import csv
import io
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from . import qodercn_credits
from . import trace
from .apps import find_exe, launch
from .paths import LOG_DIR

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "ui_claim.ps1"
SCRIPT_AUTOCLAW_OCR = ROOT / "scripts" / "ui_claim_autoclaw.ps1"
SCRIPT_MINIMAX_OCR = ROOT / "scripts" / "ui_claim_minimax.ps1"
SCRIPT_LOBSTERAI_OCR = ROOT / "scripts" / "ui_claim_lobsterai.ps1"
SCRIPT_TRAE_OCR = ROOT / "scripts" / "ui_claim_trae.ps1"
SCRIPT_QODERCN_OCR = ROOT / "scripts" / "ui_claim_qodercn.ps1"
SCRIPT_XIAOHUANXIONG_DETAILS = ROOT / "scripts" / "ui_claim_xiaohuanxiong.ps1"
SCRIPT_MONKEYCODE_UI = ROOT / "scripts" / "ui_claim_monkeycode.py"
TASK_TRAE_LAUNCHER = ROOT / "scripts" / "_task_trae.ps1"
# 2026-10-11：TRAE SOLO CN（Trae）已合并进 Trae CN，旧安装目录只剩 debug.log。
# 两个产品向来共用同一个积分账户，所以台账继续只用 `trae` 一条，不新增账户。
TRAE_PROCESS = "Trae CN"
# Qoder CN 的进程名/主窗口标题都是 "Qoder CN"（exe 名带空格）。
QODERCN_PROCESS = "Qoder CN"

PS = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass"]


def _strip_double_bom(path: Path) -> int:
    """2026-12-02：ui_claim_trae.ps1 两次被外部改坏（疑似 Trae IDE 热退出缓冲
    恢复，冷启动后 13 秒内重写，工作区 blob 两次同为 685a42d）——双重 BOM 使
    param 不再是首语句，解析报「赋值表达式无效」，签到 pending。每次领取前剥
    掉多余 BOM 只保留一个，外部再坏也会在下一次尝试前被修掉。返回 BOM 个数。"""
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    n = 0
    while data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
        n += 1
    if n > 1:
        try:
            path.write_bytes(b"\xef\xbb\xbf" + data)
        except OSError:
            pass
    return n


DEFAULT_CLICK = ("签到", "立即签到", "立即领取", "打卡")
DEFAULT_ALREADY = ("已签到", "今日已签", "已领取", "已打卡")
DEFAULT_SUCCESS = ("签到成功", "领取成功", "打卡成功", "连续签到")

# process substring, optional SendKeys
RECIPES: dict[str, dict[str, Any]] = {
    "workbuddy": {"process": ["WorkBuddy"], "sendkeys": ""},
    "minimax": {"process": ["MiniMax"], "sendkeys": "/checkin{ENTER}"},
    "trae": {"process": ["TRAE", "Trae"], "sendkeys": ""},
    "autoclaw": {"process": ["AutoClaw"], "sendkeys": ""},
    "lobsterai": {"process": ["LobsterAI", "Lobster"], "sendkeys": ""},
    # 网页登录态失效时的小浣熊桌面客户端兜底。成功仍以界面明确状态为准，
    # 不在 generic ui_claim.ps1 里凭「点击过」直接记签到。
    "xiaohuanxiong": {
        "process": ["商汤小浣熊", "小浣熊", "raccoon", "XiaoHuanXiong"],
        "sendkeys": "",
    },
}


def skip_ui() -> bool:
    return os.environ.get("AGENT_CREDIT_SKIP_UI", "").strip() in ("1", "true", "yes")


# 提权跑的 ps1 由 UAC 另起一个窗口，它的 stdout 我们拿不到，只能读它自己写的日志。
# 文件名与各脚本里的 $logPath 对应（见各 ps1 顶部的 Log 函数）。
_PS1_LOG_NAME = {
    "ui_claim_lobsterai": "_lobsterai_log.txt",
}


def _ps1_log(script: Path) -> Path:
    name = script.stem
    return LOG_DIR / _PS1_LOG_NAME.get(name, "ps1_%s.log" % name.replace("ui_claim_", "", 1))


def _read_payload(result_path: Path) -> dict[str, Any] | None:
    """结果文件可能正被写入（读到半个 JSON 是常态）——解析失败就当还没好。"""
    if not result_path.exists():
        return None
    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if isinstance(payload, dict) and payload.get("status"):
        return payload
    return None


def _wait_elevated(script: Path, result_path: Path, timeout: int) -> tuple[bool, str]:
    """UAC 提权后的等待：tail 日志 + 心跳，别让黑框干等没反馈。"""
    tailer = trace.LogTailer(_ps1_log(script), label=script.stem)
    got, payload = trace.wait_for(
        lambda: _read_payload(result_path), timeout=timeout, label=script.stem, tailer=tailer,
    )
    if not got:
        return False, f"提权签到超时（{timeout}s），请查看客户端窗口状态"
    status = str(payload.get("status") or "")
    detail = str(payload.get("detail") or status)
    return status in ("ok", "already"), detail


def _claim_autoclaw() -> tuple[bool, str]:
    """AutoClaw route: screenshot+OCR+click, run ELEVATED.

    Its CEF a11y tree is disabled (no UIA), and simulated clicks are blocked by
    UIPI unless elevated. So we launch an elevated helper via UAC and read the
    JSON result file it writes.
    """
    if not SCRIPT_AUTOCLAW_OCR.is_file():
        return False, f"缺少 {SCRIPT_AUTOCLAW_OCR}"
    if find_exe("autoclaw") is None:
        return False, "未找到客户端，请手动打开后签到"

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    result_path = LOG_DIR / "autoclaw_claim.json"
    if result_path.exists():
        result_path.unlink()

    args = (
        "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \""
        + str(SCRIPT_AUTOCLAW_OCR) + "\" -OutFile \"" + str(result_path) + "\""
    )
    trace.note("请求 UAC 提权运行 AutoClaw 签到脚本（超时 300s）")
    ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell", args, None, 0)
    if ret <= 32:
        return False, "UAC 未确认，AutoClaw 自动签到需要提权才能点击（可手动签到后 record 入账）"
    trace.note("提权窗口已拉起，等待结果文件…")
    # 2026-12-18：签到卡是云端下发 + 列表懒加载，脚本内等待从 30s 放宽到 90s
    # （还会重试入口/滚动），外层等待同步放宽，别在卡片刚出来前把进程掐掉。
    return _wait_elevated(SCRIPT_AUTOCLAW_OCR, result_path, 300)


def _run_elevated_ps1(script: Path, result_path: Path, timeout: int = 240) -> tuple[bool, str]:
    """Run a claim ps1 ELEVATED via UAC and read the JSON result it writes.

    Elevation is mandatory in this environment: a non-elevated launch from the
    automation session cannot start the GUI client at all (no process appears),
    and UIPI blocks non-elevated input into an elevated window. Verified 2026-09-27
    for MiniMax ("今日已签到") and LobsterAI.
    """
    if not script.is_file():
        return False, f"缺少 {script}"

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if result_path.exists():
        result_path.unlink()

    args = (
        "-NoProfile -ExecutionPolicy Bypass -File \""
        + str(script) + "\" -OutFile \"" + str(result_path) + "\""
    )
    trace.note(f"请求 UAC 提权运行 {script.name}（超时 {timeout}s）")
    ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell", args, None, 0)
    if ret <= 32:
        return False, "UAC 未确认：需要提权才能拉起客户端并点击（可手动签到后用 record 入账）"
    trace.note("提权窗口已拉起，等待结果文件…")
    return _wait_elevated(script, result_path, timeout)


def _claim_minimax() -> tuple[bool, str]:
    """MiniMax Code route: launch elevated, screenshot + OCR + OS-level click.

    The generic UIA route cannot touch it: InvokePattern.Invoke() is script-layer
    dispatch (isTrusted=false) and gets filtered by the frontend. This script uses
    SetCursorPos + mouse_event, which enters the OS input queue (isTrusted=true).

    Must run ELEVATED (see _run_elevated_ps1). The ps1 brings the window forward
    itself and waits for the cold-start render.
    """
    return _run_elevated_ps1(SCRIPT_MINIMAX_OCR, LOG_DIR / "minimax_claim.json")


def _read_result(result_path: Path) -> tuple[bool, str]:
    """Interpret the JSON the ps1 helpers write."""
    if not result_path.exists():
        return False, "签到脚本未产出结果文件"
    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False, "签到结果文件无法解析"
    if not isinstance(payload, dict):
        return False, "签到结果格式异常"
    status = str(payload.get("status") or "")
    detail = str(payload.get("detail") or status)
    return status in ("ok", "already"), detail


def _run_ps1(script: Path, result_path: Path, timeout: int = 240,
             process_name: str = "", exe_path: str = "",
             extra_args: list[str] | None = None) -> tuple[bool, str]:
    """Run a claim ps1 at the CURRENT integrity level and read its JSON result.

    `process_name` is forwarded as -ProcessName; without it the script falls back
    to its own default, which is how a renamed client silently breaks the route.
    `extra_args` are appended verbatim (e.g. Trae's -CloseAfter).
    """
    if not script.is_file():
        return False, f"缺少 {script}"

    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if result_path.exists():
        result_path.unlink()

    cmd = PS + ["-WindowStyle", "Hidden", "-File", str(script), "-OutFile", str(result_path)]
    if process_name:
        cmd += ["-ProcessName", process_name]
    if exe_path:
        cmd += ["-ExePath", exe_path]
    if extra_args:
        cmd += extra_args
    rc, _ = trace.stream(cmd, label=script.stem, timeout=timeout, cwd=str(ROOT))
    if rc is None:
        return False, f"签到脚本超时（{timeout}s）"
    if rc:
        # pending/notfound 也会用非 0 退出，最终以结果文件为准，这里只作提示
        trace.note(f"{script.name} 退出码 {rc}（以结果文件为准）", label=script.stem)
    return _read_result(result_path)


def _launch_via_limited_task(launcher: Path, timeout: int = 150,
                             process_name: str = "", exe_path: str = "") -> tuple[bool, str]:
    """Cold-start a GUI client through a RunLevel=Limited scheduled task.

    Every direct launch path fails here: os.startfile, ShellExecute and
    subprocess.Popen all report success while producing zero processes, because
    the caller runs inside Task Scheduler / an automation sandbox rather than the
    interactive desktop. A Limited + Interactive scheduled task does land in the
    real desktop session, and Limited means no UAC prompt.

    The launcher must NOT unregister the task afterwards — its lifetime is the
    client's lifetime. Verified 2026-10-08 and 2026-10-09.
    """
    if not launcher.is_file():
        return False, f"缺少 {launcher}"
    cmd = PS + ["-File", str(launcher), "-WaitReady"]
    if process_name:
        cmd += ["-ProcessName", process_name]
    if exe_path:
        cmd += ["-ExePath", exe_path]
    trace.note(f"冷启动客户端（计划任务方式，上限 {timeout}s）", label=launcher.stem)
    rc, out = trace.stream(cmd, label=launcher.stem, timeout=timeout, cwd=str(ROOT))
    out = out.strip()
    if rc is None:
        return False, f"拉起客户端超时（{timeout}s）"
    if rc != 0:
        return False, f"拉起客户端失败 rc={rc}: {out[:200]}"
    if "EXE MISSING" in out:
        return False, out[:200]
    return True, out[-200:]


def _claim_trae() -> tuple[bool, str]:
    """Trae route: cold-start via scheduled task, then click at medium integrity.

    Deliberately NOT elevated. The previous implementation used
    ShellExecute("runas"), but elevation does not help spawn a visible window —
    it still reported "no main window within 60s" every time the client was not
    already open, which is what broke the 2026-10-08 and 2026-10-09 check-ins.

    Both halves are medium integrity here, so UIPI does not block the synthetic
    clicks (it only gates LOW -> HIGH). Same reasoning as the other helpers, just
    without the UAC detour. Fixed 2026-10-09.

    2026-10-11: TRAE SOLO CN was merged into Trae CN, so both steps are now told
    the new process name explicitly instead of relying on their own defaults.
    """
    if not SCRIPT_TRAE_OCR.is_file():
        return False, f"缺少 {SCRIPT_TRAE_OCR}"
    _strip_double_bom(SCRIPT_TRAE_OCR)

    # exe 由 Python 侧探好再显式传给 ps1：ps1 自己在计划任务上下文里推导会拿到
    # 空值（10-12 00:01 那轮就是这样 —— 客户端没拉起，白等 90s 后报 pending）。
    exe = find_exe("trae")
    exe_path = str(exe) if exe else ""
    # 只关本次新拉起的进程：签到前把 PID 记下来，收尾只杀差集。
    trae_pids_before = _proc_pids([TRAE_PROCESS])
    ok, note = _launch_via_limited_task(TASK_TRAE_LAUNCHER,
                                        process_name=TRAE_PROCESS, exe_path=exe_path)
    if not ok:
        return False, note
    # 2026-10-14：客户端由计划任务在 ps1 之外冷启动时，ps1 自己的
    # $LaunchedByUs 检测会把它当成「用户预先开着」而拒绝关窗（凌晨签完窗口
    # 一直挂桌面的根因）。launcher 仅在 preexisting procs=0 时真正启动，
    # 此时显式传 -CloseAfter，让 ps1 结束时统一清理。
    cold_started = "preexisting procs=0" in note and "started " in note
    # 2026-10-29：启动闸门已经拿到主人授权（Y/超时）或明确无人值守，Python 侧
    # 不再等空闲；不传 -IdleWaitSec 0 的话 ps1 自己的 5 分钟空闲闸门会再等一遍，
    # 用户一直活跃时还会直接返回 pending，闸门等于白问。
    # 也不再传 -CloseAfter：领取成功后要先在同一个客户端里拉明细（见下），
    # 拉完再由 Python 关掉本次冷启动的实例。
    # 2026-12-11：Trae 3.x 的账户菜单/签到卡片是合成层 overlay，PrintWindow 抓不到，
    # 屏外路线必然看不到「每日签到」。所有候选失败后允许恢复窗口切前台重试一次；
    # ps1 会在拿到前台前保存原窗口、收尾无条件还回去（-ForceRestoreForeground）。
    extra = ["-IdleWaitSec", "0", "-AllowForegroundFallback"]
    ok, detail = _run_ps1(SCRIPT_TRAE_OCR, LOG_DIR / "trae_claim.json",
                          timeout=300, process_name=TRAE_PROCESS, exe_path=exe_path,
                          extra_args=extra)
    state = _read_status(LOG_DIR / "trae_claim.json") or ("ok" if ok else "pending")
    # 2026-12-18 跨机器：另一台先签掉时，本机常见「卡片点了但抓不到已领取反馈」
    # → pending。客户端扩展导出的签到快照 checkinSnapshot.checkedIn 是权威判定
    # （beijingDayKey=今天），命中就按 already 入账，不再把 last_claim 停在旧日期。
    # 只在失败分支做，签成功不额外开窗。
    sync_ran = False
    sync_ok = False
    sync_detail = ""
    if not ok:
        already, evidence = _trae_already_today()
        if not already:
            sync_ok, sync_detail = _sync_trae_credits()
            sync_ran = True
            if sync_ok:
                already, evidence = _trae_already_today()
            else:
                trace.note(f"Trae 已签复核：拉取积分明细失败（{sync_detail}）")
        if already:
            detail = f"服务端签到快照确认今日已签到（{evidence}），未重复点击"
            ok = True
            state = "already"
        else:
            trace.note(f"Trae 未确认已签：{evidence}")
    # 2026-10-29：合并「签到 + 积分明细」。以前每日链路签完要再开一次 IDE 窗
    # （Ctrl+Shift+N）才能拿到逐条过期，多一轮开关窗口、多一次前台争抢。
    # 现在领取成功后趁同一个客户端还在，直接把 IDE 窗开出来、等 dump、登记、关窗。
    # 失败只记一笔，不改领取结果；链路的 sync 兜底会再试。
    if ok:
        if not sync_ran:
            sync_ok, sync_detail = _sync_trae_credits()
        detail += ("；积分明细已拉取（随本次对账登记）" if sync_ok
                   else f"；积分明细未拉取（{sync_detail}）")
    if cold_started:
        launched = _proc_pids([TRAE_PROCESS]) - trae_pids_before
        if launched:
            _kill_tree(launched)
            detail += "；已关闭本次启动的客户端"
    if not ok:
        return False, f"{detail}（启动日志: {note}）", state
    return True, detail, state


def _trae_already_today() -> tuple[bool, str]:
    """客户端签到快照是否已把「今天」标为已签（只读 dump，不解密、不注入）。

    返回 (是否已签, 证据说明)。快照不是今天的 / 解析失败时返回 False + 原因，
    调用方据此保持 pending，绝不把旧快照当今天的证据。
    """
    from . import trae_credits

    try:
        parsed = trae_credits.parse_dump(trae_credits.load_dump())
    except Exception as exc:  # noqa: BLE001 - 任何读取失败都只是「判不了」
        return False, f"没有可用的客户端快照：{exc}"
    refusal = trae_credits.freshness_refusal(parsed)
    if refusal:
        return False, refusal
    if parsed.get("day_key") != date.today().isoformat():
        return False, f"快照 dayKey={parsed.get('day_key')} 不是今天"
    if not parsed.get("claimed_today"):
        return False, "快照 checkedIn=false"
    return True, (
        f"checkedIn=true, dayKey={parsed.get('day_key')}, "
        f"credits={parsed.get('claim_credits')}, extra={parsed.get('claim_extra')}, "
        f"余额={parsed.get('total')}"
    )


def _sync_trae_credits() -> tuple[bool, str]:
    """在 Trae 已打开的前提下把积分明细拉新鲜（不写账），返回 (ok, 说明)。

    登记交给 checkin 末尾的 sync：那边用的是同一份内存账本，最后统一落盘；
    这里若另起 `credit.py sync`，写进去的条目会被随后的整体保存覆盖。
    """
    script = ROOT / "scripts" / "trae_credit_sync.ps1"
    if not script.is_file():
        return False, f"缺少 {script}"
    rc, out = trace.stream(PS + ["-File", str(script), "-NoRecord"],
                           label="trae_credit_sync", timeout=240)
    if rc is None:
        return False, "同步脚本超时（240s）"
    try:
        payload = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, "同步脚本没有返回结果"
    return bool(payload.get("ok")), str(payload.get("error") or payload.get("steps"))


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def _user_idle_seconds() -> float:
    """Seconds since the last keyboard/mouse input on this desktop."""
    info = _LastInputInfo()
    info.cbSize = ctypes.sizeof(_LastInputInfo)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 1e9
    tick = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((tick - info.dwTime) & 0xFFFFFFFF) / 1000.0


def _wait_for_user_idle(timeout: int, threshold: int, label: str) -> bool:
    """Wait until the user has been idle for `threshold` seconds, at most `timeout`.

    2026-10-22: Qoder's off-screen check-in briefly brings the window back for a
    real SendInput click (the campaign webview ignores synthetic mouse messages).
    Moving it while the owner is actively using the machine is exactly the
    interference this gate exists to avoid. Timeout proceeds anyway -- a missed
    sign-in is worse than a short flash -- but the ps1 then uses minimal exposure.
    """
    idle = _user_idle_seconds()
    if idle >= threshold:
        return True
    trace.note(f"{label} 空闲闸门：用户活跃（空闲 {idle:.0f}s），最多等 {timeout}s")
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(10)
        idle = _user_idle_seconds()
        if idle >= threshold:
            trace.note(f"{label} 空闲闸门：已空闲 {idle:.0f}s，继续")
            return True
    trace.note(f"{label} 空闲闸门：等待超时（{timeout}s），按最小暴露模式继续")
    return False


QODER_IDLE_WAIT_SEC = 300
QODER_IDLE_THRESHOLD_SEC = 60

# 自动化启动过 Qoder、但因 pending/failed 留在桌面的标记。下一轮复用同一实例
# 签成功后要靠它认领并关窗；不能只靠「本次运行新拉起的 PID」。
QODER_LAUNCH_STATE = LOG_DIR / "qodercn_launch.json"
QODER_LAUNCH_TTL_SEC = 6 * 3600


def _read_qoder_launch_state() -> dict[str, Any] | None:
    try:
        payload = json.loads(QODER_LAUNCH_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    try:
        at = datetime.strptime(str(payload.get("at") or ""), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    if (datetime.now() - at).total_seconds() > QODER_LAUNCH_TTL_SEC:
        return None
    return payload


def _write_qoder_launch_state(pids: set[int]) -> None:
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        QODER_LAUNCH_STATE.write_text(json.dumps({
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "started_pids": sorted(pids),
        }, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        trace.note(f"Qoder CN 启动标记写入失败：{exc}")


def _clear_qoder_launch_state() -> None:
    try:
        QODER_LAUNCH_STATE.unlink(missing_ok=True)
    except OSError:
        pass


def _read_status(result_path: Path) -> str:
    """只取 ps1 结果文件里的 status（ok/already/pending/...）。"""
    try:
        payload = json.loads(result_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    return str(payload.get("status") or "") if isinstance(payload, dict) else ""


QODERCN_CAMPAIGN_FRESH_SEC = 900


def _qodercn_claimable_fresh() -> dict[str, Any] | None:
    """客户端最近 15 分钟内的活动态，且 claimable=True 才返回。

    用途：ps1 的「已领取」是 OCR 文本判定，聊天面板常年有这些词（2026-10-31
    实锤：服务端 claimable=true，脚本却返回 already、整轮没点）。客户端自己的
    [Campaign] 日志是独立信号，两者打架时以「还能领」为准，宁可不记账。
    """
    try:
        camp = qodercn_credits.find_campaign_state()
    except Exception:
        return None
    if not camp or not camp.get("claimable"):
        return None
    try:
        when = datetime.strptime(str(camp.get("recorded_at")), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    if (datetime.now() - when).total_seconds() > QODERCN_CAMPAIGN_FRESH_SEC:
        return None
    return camp


def _qodercn_usage_fresh(after: float | None = None) -> bool:
    """客户端日志里已有当天（且不早于 after）的用量记录。

    有就不必再点开「我的用量」：那一步要搬一次窗口、等面板渲染，
    实测 30–40s；记录已经是今天的最新值，对账直接可读。
    """
    try:
        record = qodercn_credits.find_usage_record()
    except Exception:
        return False
    if not qodercn_credits.is_fresh(record):
        return False
    if after is None:
        return True
    try:
        when = datetime.strptime(str(record.get("recorded_at")), "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return True
    return when.timestamp() >= after - 5


def _claim_qodercn() -> tuple[bool, str]:
    """Qoder CN route: raise the client window, then click 「领取」 in the daily
    campaign webview (每日领 100 Credits).

    The claim lives in a server-delivered webview that UIA cannot see (main window
    exposes only ~13 UIA elements, none claim-related), so this is OCR + OS-level
    click -- same route shape as Trae. Deliberately NOT elevated: Qoder CN is a
    normal medium-integrity install, and the ps1 runs at the same integrity, so
    UIPI does not gate the synthetic clicks. No plaintext token lives under
    ~/.qoder-cn/.auth, so external direct-sign is off the table per SAFETY.md.
    """
    if not SCRIPT_QODERCN_OCR.is_file():
        return False, f"缺少 {SCRIPT_QODERCN_OCR}"

    exe = find_exe("qodercn")
    exe_path = str(exe) if exe else ""
    if exe is None:
        return False, "未找到 Qoder CN 客户端，请手动打开后签到"
    # 2026-10-22：先等用户空闲，再拉起/搬动 Qoder。窗口没开时这一步避免冷启动
    # 的窗口打断主人；已经在用时避免把窗口搬到屏外。ps1 侧还有一层兜底，
    # 但这里先等可以覆盖「冷启动」这一段，ps1 调用时传 -IdleWaitSec 0。
    # 2026-10-23：checkin 的 UI 共享闸门只等一次；它通过后这里不再重复等。
    if os.environ.get("AGENT_CREDIT_SHARED_IDLE_DONE", "").strip().lower() in ("1", "true", "yes"):
        trace.note("Qoder CN 空闲闸门：由 UI 共享闸门完成，跳过")
    else:
        _wait_for_user_idle(QODER_IDLE_WAIT_SEC, QODER_IDLE_THRESHOLD_SEC, "Qoder CN")
    # 客户端没在跑就先拉起（os.startfile 尽力而为；计划任务上下文里若起不来，
    # ps1 会以 notfound 退出，checkin 退化为 pending，不会误记账）。
    # 2026-11-11：存在性按「进程」判断，不按主窗口。托盘/最小化时
    # MainWindowHandle 可能为 0，旧逻辑会误判成没开、再拉一个实例，
    # 收尾时两个一起关掉——用户原本那个就没了。
    # 上一轮自动化启动、因 pending/failed 留在桌面的实例：本轮复用并负责收尾。
    # 没有这个标记时，重试签成功也不会关窗（2026-11-13 00:29 实况）。
    prior_state = _read_qoder_launch_state()
    pids_before = _proc_pids([QODERCN_PROCESS])
    had_process = bool(pids_before)
    had_window = _has_main_window([QODERCN_PROCESS])
    inherited = bool(prior_state)
    if prior_state and had_process:
        started = set(prior_state.get("started_pids") or [])
        if started and not (pids_before & started):
            trace.note("Qoder CN 现有实例不是上一轮自动化启动的，按主人实例处理")
            inherited = False
    # 只有「干净启动」或「复用上一轮自动化启动的实例」才由我们收尾；
    # 启动前就有窗口的，那是主人的实例，绝不关。
    owned_by_us = inherited
    if inherited and (had_process or had_window):
        trace.note("Qoder CN 复用上一轮自动化启动的实例，签完一并关闭")
    launched_by_us = False
    if not had_process:
        try:
            launch("qodercn")
        except FileNotFoundError:
            return False, "未找到 Qoder CN 客户端，请手动打开后签到"
        launched_by_us = True
        # 启动前没有窗口、也没有遗留标记，才确认「这个实例是我们的」；
        # 有窗口说明是主人（或上一轮）开着的，不能凭 PID 差集去关。
        if not had_window and not prior_state:
            _write_qoder_launch_state(_proc_pids([QODERCN_PROCESS]))
            owned_by_us = True
        # 2026-10-30：这里原来等 90s，ps1 里再等 90s，最坏 180s 白等（10-30 00:03
        # 那轮就是这么耗掉的）。Python 侧只等进程/窗口「起来」——30s 足够冷启动冒头，
        # 真正的等待交给 ps1 一次做完；心跳日志避免黑框看起来卡死。
        deadline = time.time() + 30
        next_beat = deadline - 10
        while time.time() < deadline:
            if _has_main_window([QODERCN_PROCESS]):
                trace.note("Qoder CN 主窗口已出现（Python 侧）")
                break
            if time.time() >= next_beat:
                trace.note("Qoder CN 等待主窗口 … 最多 30s")
                next_beat = time.time() + 10
            time.sleep(3)
    elif not had_window:
        trace.note("Qoder CN 进程已在但暂无主窗口，复用现有实例（不再拉第二个）")
    else:
        trace.note("Qoder CN 主窗口已在，跳过冷启动等待")

    # 2026-10-22 方案甲：窗口停屏外 + PrintWindow + BringBack 点击，链路比旧版长；
    # 空闲等待已在上面做过，ps1 不再等（-IdleWaitSec 0），超时放宽到 300s。
    # 2026-10-30：窗口已在时把 ps1 的等待降到 20s；本次冷启动才给满 90s。
    claim_at = time.time()
    ok, detail = _run_ps1(SCRIPT_QODERCN_OCR, LOG_DIR / "qodercn_claim.json",
                          timeout=300, process_name=QODERCN_PROCESS, exe_path=exe_path,
                          extra_args=["-IdleWaitSec", "0",
                                      "-WindowWaitSec", "20" if had_window else "60"])
    # 2026-10-31：OCR 判「已领取」与客户端活动态打架时不认 already、不记 +100。
    # 宁可 pending 让主人确认，也不把没到账的奖励写进台账（连签会虚高）。
    if ok and _read_status(LOG_DIR / "qodercn_claim.json") == "already":
        camp = _qodercn_claimable_fresh()
        if camp:
            trace.note(
                f"Qoder CN：客户端活动态仍 claimable（{camp.get('recorded_at')}，"
                f"{camp.get('source')}），脚本却判「已领取」；本轮按 pending 处理")
            return False, (
                f"客户端活动态仍 claimable（{camp.get('recorded_at')}），但脚本判了「已领取」；"
                f"本轮不记 +100，请在权益中心确认后手动领取。原始结果：{detail}"
            )
    # 2026-10-29：领取成功后趁窗口还开着，立刻点开一次「我的用量」，让客户端把当天
    # 用量写进自己的日志。以前这一步由每日链路单独再开一次 Qoder 来做（实测多花
    # 2–4 分钟：冷启动 + 120s 空闲闸门）。失败只记一笔，不改领取结果；链路兜底会再点。
    if ok:
        # 压缩：客户端日志里已经有「本次领取之后」的今日用量，就直接复用，
        # 不再点开「我的用量」（省 30–40s，也少一次搬窗口/抢焦点）。
        claim_status = _read_status(LOG_DIR / "qodercn_claim.json")
        if _qodercn_usage_fresh(claim_at if claim_status == "ok" else None):
            detail += "；用量记录已是今日最新，跳过「我的用量」"
            trace.note("Qoder CN：客户端日志已有今日用量，跳过打开「我的用量」")
        else:
            usage_ok, usage_detail = _run_ps1(
                SCRIPT_QODERCN_OCR, LOG_DIR / "qodercn_usage.json",
                timeout=150, process_name=QODERCN_PROCESS, exe_path=exe_path,
                extra_args=["-Usage", "-IdleWaitSec", "0", "-WindowWaitSec", "20"])
            detail += "；已点开「我的用量」" if usage_ok else f"；用量面板未打开（{usage_detail}）"
    # 本次冷启动/接管的实例收尾都关掉（与 Trae/LobsterAI/MonkeyCode 一致）；
    # 2026-12-22 主人定调：失败也照常收尾，无人值守跑完桌面不该堆着客户端——
    # 诊断信息已落在 qodercn_claim.json / 当日日志，不需要把窗口留在桌面上。
    # 2026-11-13：首轮 pending、下一轮复用同一实例时也要能收尾，否则窗口
    # 会一直挂在桌面上；归属以启动标记为准，不靠「本轮是否新拉起」。
    if owned_by_us:
        launched = _proc_pids([QODERCN_PROCESS])
        if launched_by_us:
            launched -= pids_before
        killed = False
        if launched:
            _kill_tree(launched)
            killed = True
        elif _read_qoder_launch_state():
            # 枚举失败时不能凭空集判断「没进程」：标记说明实例是自动化启动的，
            # 退回旧实现按映像名收尾。
            killed = _kill_by_image(QODERCN_PROCESS)
        if killed:
            detail += "；已关闭本次启动的客户端"
        # 已签成功就不再保留标记：即使收尾失败，下一轮也不会再认领这个窗口。
        _clear_qoder_launch_state()
    return ok, detail


def _lobsterai_already_today() -> tuple[bool, str]:
    """服务端发放明细里是否已有今天的每日登录奖励（只读，不解密、不点界面）。

    2026-12-19：屏外抓帧连续空白时 ps1 会报 `no claim path worked`，但服务端
    其实早已到账（当天 +100、台账也对）。此时继续回落 pending 只会制造待办，
    以服务端逐条发放记录为准判 already。
    """
    from . import lobsterai_credits

    try:
        data = lobsterai_credits.fetch()
    except Exception as exc:  # noqa: BLE001 - 查询失败只是「判不了」
        return False, f"服务端明细查询失败：{exc}"
    hits = lobsterai_credits.today_campaign(data)
    if not hits:
        return False, "服务端明细里没有今日每日登录奖励记录"
    amount = sum(float(r.get("credits") or 0) for r in hits)
    return True, (f"服务端明细 {lobsterai_credits.local_today().isoformat()} 已到账"
                  f"每日登录奖励 +{amount:g}（{hits[0].get('earnedAt')}）")


def _claim_lobsterai() -> tuple[bool, str, str]:
    """LobsterAI route: elevate, wait for the AI engine to finish booting, then
    click the top-right daily-points card and the follow-up claim button.

    返回 (ok, detail, state)。脚本失败时先查服务端明细：今天这笔已到账就按
    already 入账（不再回落 pending），否则保持脚本原始状态。
    """
    result_path = LOG_DIR / "lobsterai_claim.json"
    ok, detail = _run_elevated_ps1(SCRIPT_LOBSTERAI_OCR, result_path)
    # 2027-01-01：任何 ok 都必须过服务端明细复核。01:38 脚本点中促销按钮
    # 「立即解锁」后以「领取按钮消失」判 ok，台账白记 +100（连签虚高），
    # 服务端明细却没有当日发放记录。宁可 pending，不记一笔假的。
    time.sleep(2)
    already, evidence = _lobsterai_already_today()
    if ok:
        if already:
            return True, f"{detail}；{evidence}", _claim_state(result_path, ok)
        trace.note(f"LobsterAI：脚本判已领取但{evidence}，按 pending 处理，不记入账")
        return False, f"脚本判已领取但{evidence}，不记入账；请人工核对后重跑", "pending"
    if already:
        trace.note(f"LobsterAI：客户端脚本未复核成功（{detail}），但{evidence}，按已到账处理")
        return True, f"服务端明细确认今日已到账（{evidence}）；客户端脚本未复核成功：{detail}", "already"
    trace.note(f"LobsterAI：客户端脚本未复核成功（{detail}），{evidence}")
    return False, detail, _claim_state(result_path, ok)


def _claim_xiaohuanxiong() -> tuple[bool, str]:
    """Open client, then claim / verify today's grant in points details.

    2026-12-11 机制变更：客户端不再「打开即发」，出现「领取积分」按钮（今日积分
    待领取），点击后弹滑块安全验证。本 helper 跑 ui_claim_xiaohuanxiong.ps1：
    附加已运行客户端 → 点「领取积分」→ 出滑块即停并返回 manual（需要人工
    拖动），绝不模拟/绕过验证（SAFETY 红线）；已领取则以积分明细今日 +N 条目或
    界面「已领取」态为成功证据。脚本自身绝不重启客户端（已拆除 Restart-WithA11y），
    关闭「本次新拉起实例」统一由这里按 PID 差集收尾。
    """
    if not SCRIPT_XIAOHUANXIONG_DETAILS.is_file():
        return False, f"缺少 {SCRIPT_XIAOHUANXIONG_DETAILS}"
    if find_exe("xiaohuanxiong") is None:
        return False, "未找到小浣熊客户端"
    recipe = RECIPES["xiaohuanxiong"]
    launched = False
    # 2026-12-08：launch() 前记录存量同名 PID，签成功后只杀「本次新拉起的差集」
    # （主人开着的实例绝不碰）。此前这条路线签完没有任何收尾——launch 拉起的
    # 客户端会一直赖在桌面；ps1 侧 Close-OwnInstance 只清理「a11y 自愈重启」
    # 拉起的实例（restartedProcId=-1 时一律不杀），冷启动场景无人善后。
    # 现与 Qoder/Trae/LobsterAI/MonkeyCode 的收尾约定对齐：收尾就关。
    # 2026-12-22 主人定调：失败（pending/failed）也照常关掉，别把客户端留在桌面。
    pids_before = _proc_pids(recipe["process"])
    if not _has_main_window(recipe["process"]):
        launch("xiaohuanxiong")
        launched = True
        time.sleep(2)
    result_path = LOG_DIR / "xiaohuanxiong_claim.json"
    # 2026-12-29：先删旧结果文件。脚本中途崩掉不写 OutFile 时，昨天的 ok 会被
    # _read_result 当成今天到账（其余路线本来就会先删，这条漏了）。
    if result_path.exists():
        result_path.unlink()
    cmd = PS + [
        "-WindowStyle", "Hidden", "-File", str(SCRIPT_XIAOHUANXIONG_DETAILS),
        "-OutFile", str(result_path),
        "-ProcessMatch", "|".join(recipe["process"]),
        "-ExpectedAmount", "300", "-WaitSeconds", "45",
    ]
    def _finish(detail: str) -> str:
        """收尾：本次 launch() 拉起的实例，无论核对结果如何都关掉。"""
        if not launched:
            return detail
        fresh = _proc_pids(recipe["process"]) - pids_before
        if fresh:
            _kill_tree(fresh)
            return detail + "；已关闭本次启动的客户端"
        # 差集为空=ps1 自愈场景已自行清理，或枚举失败。绝不按映像名兜底
        # （会误杀宿主 Box-Agent 的常驻 MCP 服务与主人在用的实例）。
        trace.note("小浣熊收尾：差集为空（ps1 已自清或枚举失败），跳过")
        return detail

    rc, _ = trace.stream(cmd, label="xiaohuanxiong_details", timeout=90, cwd=str(ROOT))
    if rc is None:
        return False, _finish("小浣熊积分详情核对超时")
    ok, detail = _read_result(result_path)
    detail = _finish(detail)
    return ok, (f"已启动客户端；{detail}" if launched else detail)


def _monkeycode_server_claimed() -> tuple[bool, str]:
    """只读服务端 wallet/checkin：这个账户今天是否已领（跨机器标记的唯一可靠来源）。

    两台登同一个账户，一台领到即账户已领。2026-12-29 IMINI 网页登录态失效
    （NEED_LOGIN）、又没装桌面客户端，把「另一台已领」记成了 failed；其实
    `/api/v1/users/wallet/checkin` 的 checked_in 就能证明。查不到凭据/网络失败
    只是「判不了」，绝不干扰正常领取。
    """
    try:
        from . import mc_credits

        info = mc_credits.fetch_credits()
    except Exception as exc:  # noqa: BLE001 - 查询失败只是判不了
        return False, f"服务端复核不可用：{exc}"
    if info.get("claimed_today") is True:
        return True, f"服务端 checked_in=true，余额 {info.get('balance')}"
    return False, f"服务端 checked_in={info.get('claimed_today')}，余额 {info.get('balance')}"


def _claim_monkeycode() -> tuple[bool, str, str]:
    """Run the installed Tauri client's UIA flow after the web login expires.

    The helper performs its own read-only API pre-check, refuses login pages and
    blind clicks, and confirms checked_in=true before reporting success.

    2026-12-29：拉起前先问一次服务端。上一轮实测账户已在另一台领取时，冷启动
    客户端只会白等；有 checked_in=true 就直接记 already（不启动、不点击）。
    """
    already, evidence = _monkeycode_server_claimed()
    if already:
        trace.note(f"MonkeyCode：{evidence}，同账户已在另一台领取，不启动客户端")
        return True, f"同账户已在另一台领取（{evidence}），本机未启动客户端", "already"
    if not SCRIPT_MONKEYCODE_UI.is_file():
        return False, f"缺少 {SCRIPT_MONKEYCODE_UI}；{evidence}", "failed"
    if find_exe("monkeycode_credit") is None:
        return False, f"未找到 MonkeyCode 客户端；{evidence}", "pending"
    result_path = LOG_DIR / "monkeycode_claim.json"
    if result_path.exists():
        result_path.unlink()
    cmd = [
        sys.executable, "-u", str(SCRIPT_MONKEYCODE_UI),
        "--settle", "20", "--no-idle-gate",
    ]
    rc, _ = trace.stream(cmd, label="monkeycode_client", timeout=180, cwd=str(ROOT))
    if rc is None:
        return False, f"MonkeyCode 客户端签到核对超时；{evidence}", "failed"
    ok, detail = _read_result(result_path)
    if ok:
        return True, detail, "ok"
    return False, f"{detail}；{evidence}", "failed"


UI_ROUTE_IDS = ("autoclaw", "minimax", "lobsterai", "trae", "qodercn", "monkeycode_credit")


def has_ui_route(account_id: str) -> bool:
    """该账户是否有**可用的** UI 路径。

    checkin() 用它决定「外部命令失败后要不要回落到 UI」。没有这个判断时，
    一个声明了 `claim_mode: ui` 但其实没有 UI 配方的账户会白回落到一条死路，
    最终报出「无 UI 配方」，把外部命令**真实的**失败原因盖掉。
    2026-10-11 MonkeyCode 上午那轮就是这么被掩盖的——排查时白绕了一圈。
    """
    return account_id in UI_ROUTE_IDS or account_id in RECIPES


def _claim_state(result_path: Path, ok: bool) -> str:
    """ps1/py 助手写的结果文件里原始 status（ok/already/pending/manual/...）。

    没有结果文件时按 (ok ? ok : pending) 兜底，保持旧行为。
    """
    status = _read_status(result_path)
    return status or ("ok" if ok else "pending")


# 各账户 claim 结果文件：checkin 结束前把**最终判定**回写进去（见 claim()）。
_CLAIM_STATE_FILES = {
    "autoclaw": "autoclaw_claim.json",
    "minimax": "minimax_claim.json",
    "lobsterai": "lobsterai_claim.json",
    "trae": "trae_claim.json",
    "qodercn": "qodercn_claim.json",
    "xiaohuanxiong": "xiaohuanxiong_claim.json",
    "monkeycode_credit": "monkeycode_claim.json",
}
# 未成功的合法状态：保留脚本原话，绝不升级成 ok/already。
_UNSUCCESS_STATES = ("pending", "failed", "notfound", "manual", "skip", "login_expired")


def _align_claim_state(path: Path, ok: bool, state: str, detail: str) -> str:
    """把最终判定写回结果文件，返回写回的 status。

    规则（2026-12-29 定调）：
      * 已到账（ok=True，含 already）→ status 只能是 ok / already，不能留 pending；
      * 未成功（ok=False）→ 保留脚本原始状态（pending/failed/notfound/manual/skip），
        绝不写成成功——「pending」不是成功，只是还没确认。脚本这轮没写文件时
        文件里可能还留着上一轮/昨天的 ok，这里一并压回失败，不让它冒充今天到账。
    脚本原始状态与新状态不同时记在 helper_status，原始证据不丢。
    """
    current = _read_status(path)
    if ok:
        final = "already" if state == "already" else "ok"
    elif current in _UNSUCCESS_STATES:
        final = current
    else:
        final = state if state in _UNSUCCESS_STATES else "failed"
    payload = _read_payload(path) or {}
    payload["status"] = final
    payload["detail"] = detail
    payload["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if current and current != final:
        payload["helper_status"] = current
    try:
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except OSError as exc:
        trace.note(f"claim 结果文件写回失败（{path.name}）：{exc}")
    return final


def claim(account_id: str) -> tuple[bool, str, str]:
    """Drive the installed desktop client.

    返回 (ok, detail, state)。ok 为 True 表示「今日已签」——`already` 也算成功
    （跨机器时另一台先签、本机只补台账）；state 是**最终判定**，供 checkin 区分
    already / manual（需要人工处理）。

    2026-12-29：无论走哪条路线，最终判定都回写进该账户的 claim 结果文件。以前
    只有脚本自己写的原始状态（LobsterAI 明明服务端已到账、文件里还是 pending），
    读日志的人/脚本很容易把中间态当结论；现在 status=最终判定，脚本原始状态留在
    helper_status 里备查。
    """
    ok, detail, state = _claim_route(account_id)
    path = _CLAIM_STATE_FILES.get(account_id)
    if path is not None:
        state = _align_claim_state(LOG_DIR / path, ok, state, detail)
    return ok, detail, state


def _claim_route(account_id: str) -> tuple[bool, str, str]:
    """真正的领取动作，返回脚本侧的原始结果（不改结果文件）。"""
    if account_id == "autoclaw":
        ok, detail = _claim_autoclaw()
        return ok, detail, _claim_state(LOG_DIR / "autoclaw_claim.json", ok)
    if account_id == "minimax":
        ok, detail = _claim_minimax()
        return ok, detail, _claim_state(LOG_DIR / "minimax_claim.json", ok)
    if account_id == "lobsterai":
        return _claim_lobsterai()
    if account_id == "trae":
        return _claim_trae()
    if account_id == "qodercn":
        ok, detail = _claim_qodercn()
        return ok, detail, _claim_state(LOG_DIR / "qodercn_claim.json", ok)
    if account_id == "xiaohuanxiong":
        ok, detail = _claim_xiaohuanxiong()
        return ok, detail, _claim_state(LOG_DIR / "xiaohuanxiong_claim.json", ok)
    if account_id == "monkeycode_credit":
        return _claim_monkeycode()
    recipe = RECIPES.get(account_id)
    if recipe is None:
        return False, "无 UI 配方", "failed"
    exe = find_exe(account_id)
    if exe is None:
        return False, "未找到客户端，请手动打开后签到", "pending"
    if not SCRIPT.is_file():
        return False, f"缺少 {SCRIPT}", "failed"

    launched = False
    if not _has_main_window(recipe["process"]):
        launch(account_id)
        launched = True
        time.sleep(2)

    cmd = [
        "powershell",
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(SCRIPT),
        "-ProcessMatch",
        "|".join(recipe["process"]),
        "-ClickName",
        "|".join(DEFAULT_CLICK),
        "-AlreadyName",
        "|".join(DEFAULT_ALREADY),
        "-SuccessName",
        "|".join(DEFAULT_SUCCESS),
        "-WaitSeconds",
        "45",
    ]
    sendkeys = (recipe.get("sendkeys") or "").strip()
    if sendkeys:
        cmd.extend(["-SendKeys", sendkeys])

    rc, out = trace.stream(cmd, label="ui_claim", timeout=90)
    if rc is None:
        return False, "UI 签到超时", "pending"

    payload = _last_json(out)
    if not payload:
        err = out.strip()[-300:]
        return False, f"UI 脚本无结果 {err or rc}", "failed"

    status = str(payload.get("status") or "")
    detail = str(payload.get("detail") or status)
    if launched:
        detail = f"已启动客户端；{detail}"
    if status in ("ok", "already"):
        return True, detail, status
    return False, detail, status or "pending"


def _tasklist_pids(process_names: list[str]) -> set[int] | None:
    """tasklist 兜底（不依赖 PowerShell）。枚举失败返回 None。"""
    try:
        out = subprocess.check_output(
            ["tasklist", "/FO", "CSV", "/NH"],
            stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
            errors="replace", timeout=15)
    except (subprocess.SubprocessError, OSError, ValueError):
        return None
    wanted = [name.lower() for name in process_names]
    pids: set[int] = set()
    for row in csv.reader(io.StringIO(out)):
        if len(row) < 2:
            continue
        image = row[0].strip().lower()
        if image.endswith(".exe"):
            image = image[:-4]
        if any(image.startswith(name) for name in wanted) and row[1].isdigit():
            pids.add(int(row[1]))
    return pids


def _proc_pids(process_names: list[str]) -> set[int]:
    """当前同名进程的 PID 集合（用于只关本次新拉起的实例）。

    2026-11-13：整表 `Get-Process | Where-Object` 在隐藏任务上下文里会超时
    （当天 Qoder 签完没关窗就是这么来的）。改为按名字过滤，再加 tasklist 兜底；
    失败必须留日志——静默返回空集会让调用方误判「没有进程」。
    """
    if not process_names:
        return set()
    names = ",".join(
        "(Get-Process -Name '%s*' -ErrorAction SilentlyContinue | "
        "ForEach-Object { $_.Id })" % name.replace("'", "''")
        for name in process_names)
    script = "(@(%s) | Sort-Object -Unique) -join ','" % names
    try:
        out = subprocess.check_output(
            PS + ["-NonInteractive", "-Command", script],
            stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace", timeout=15)
        return {int(x) for x in (out or "").split(",") if x.strip().isdigit()}
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired,
            FileNotFoundError, ValueError) as exc:
        trace.note(f"进程枚举（PowerShell）失败：{type(exc).__name__}，改用 tasklist")
    pids = _tasklist_pids(process_names)
    if pids is None:
        trace.note("进程枚举（tasklist）也不可用，本轮按「没有进程」处理")
        return set()
    return pids


def _kill_by_image(process_name: str) -> bool:
    """按映像名收尾：进程枚举不可用时的兜底（旧实现的做法）。"""
    try:
        result = subprocess.run(
            ["taskkill", "/IM", process_name + ".exe", "/F"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
    except (subprocess.SubprocessError, OSError):
        return False
    return result.returncode == 0


def _kill_tree(pids: set[int]) -> None:
    """只结束指定 PID 及其子进程；用户原本开着的实例不动。"""
    for pid in pids:
        try:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, timeout=20)
        except (subprocess.SubprocessError, OSError):
            pass


def _has_main_window(process_names: list[str]) -> bool:
    """True if any matching process currently owns a visible main window.

    Background survivors (e.g. after clicking X on a tray-style app) must NOT
    count as running, or we would never relaunch to get a window back.
    """
    for name in process_names:
        try:
            out = subprocess.check_output(
                [
                    "powershell",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    "(Get-Process -Name '" + name + "*' -ErrorAction SilentlyContinue | "
                    "Where-Object { $_.MainWindowHandle -ne 0 } | Measure-Object).Count",
                ],
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, ValueError):
            continue
        try:
            if int((out or "0").strip() or "0") > 0:
                return True
        except ValueError:
            continue
    return False


def _last_json(stdout: str) -> dict[str, Any] | None:
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                return data
    return None
