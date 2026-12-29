#!/usr/bin/env python3
"""AutoClaw2（2.0）第二套签到采集 —— 冷启动等自动领取落袋，然后关掉自己拉起的实例。

背景（2026-12-01）：2.0 自带 /asset-operation/api/v1/checkin/{card,claim} 签到体系，
实验组 C=on_login 时渲染层启动即自动领取（本账号 C 组实锤；autoPopupDate 在
popup 触发的 claim settle 后写入 = 领取确实落袋）。主人当天不开 2.0 就会漏领
（11-30 双端都没开=断签实证）。本脚本：
  1. 本机 leveldb 已写当日签到标记 → 已领，直接跳过（不拉起；2026-12-29 新增）
  2. 2.0 已在跑 → 跳过（它自己的启动已处理当日领取）
  3. 键鼠门禁：先等空闲（默认最多 60s），等不到才让位退出（绝不硬抢前台）
  4. 冷启动 2.0 → 轮询账号分区 localStorage leveldb 里 autoPopupDate==今天
     → 关掉自己拉起的实例（只杀自己的 PID 树，绝不碰主人在用的实例）
  5. 轮询超时也照常关闭（可能领取失败/实验组变化/其他端已签，留给下次触发）
输出 logs/ac2_autocheckin_last.json；退出码：0 已领/已在跑/已启动；2 不确定；
3 让位；1 未安装/启动失败（detail 里写明已尝试的路径）。
停用由 checkin-plan.yaml 的 autoclaw2 计划项决定（2026-12-22 起 1.0/2.0 拆开控制：
1.0 已下线由 autoclaw 停用，2.0 自动领取只看 autoclaw2），每次运行现读。

2026-12-19 判据修订（本机实测）：这版 2.6.x 客户端**不再把签到状态写进本地
localStorage**——%APPDATA%\\AutoClaw-official 全目录（含 Partitions 分区 leveldb
的 .log/.ldb、UTF-8 与 UTF-16LE 两种编码）扫不到 autoPopupDate / zwork.checkin /
checkin.records，只有 log_sdk_v2.db 里一个 AB 配置键 checkin_card_hold。
旧判据在本机会恒为「未落盘」，于是常驻实例被误报 already_running_unclaimed、
冷启动后被误报 uncertain。现在：本地标记仍然扫（对旧版本/其他机器有效），
扫不到时如实报 already_running_unverified / launched，不再假装能本地判定；
是否真正到账由链路末尾的 autoclaw 积分明细采集（服务端镜像逐条明细）复核。

2026-12-19：以前这里是「瞬时 idle<8s 就 deferred_busy」。整条链每天只在末尾
调一次，而那之前刚跑完 UI 签到——它的真实点击/按键（mouse_event / keybd_event）
会重置 GetLastInputInfo（离线实测：这两个会归零，SetCursorPos 和合成 WM_* 消息
不会）。于是 ac2 每次正好在「自己的输入刚过去 7s」时被判成主人在用，整条自动
路线形同虚设（12-11 只成功过一次，还是 idle=94s 的偶然）。现在改成有上限地等
到连续 8s 无输入；等不到才让位，交给 _daily_chain.ps1 当天有限次重试。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGDIR = ROOT / "logs"
RESULT = LOGDIR / "ac2_autocheckin_last.json"
PROC = "AutoClaw2.exe"

sys.path.insert(0, str(Path(__file__).parent))

user32 = ctypes.WinDLL("user32", use_last_error=True)
DATE_RE = re.compile(r"(20\d{2}-\d{2}-\d{2})")
POLL_TIMEOUT_S = 90
POLL_STEP_S = 5
# 键鼠门禁：连续 IDLE_QUIET_S 无输入即可开跑；最多等 IDLE_WAIT_S 秒再让位。
# 阈值仍是 8s（主人真在敲键/动鼠标时，输入事件会不断把 idle 归零，等不到）。
IDLE_QUIET_S = 8
IDLE_WAIT_S = 60
IDLE_POLL_S = 1.0


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]


def idle_seconds() -> int:
    li = _LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not user32.GetLastInputInfo(ctypes.byref(li)):
        return 999999
    tick = ctypes.windll.kernel32.GetTickCount()
    return int(((tick - li.dwTime) & 0xFFFFFFFF) / 1000)


def wait_for_owner_idle(quiet_s: int = IDLE_QUIET_S,
                        max_wait_s: int = IDLE_WAIT_S) -> tuple[bool, int, float]:
    """等连续 quiet_s 秒无输入；返回 (是否等到, 最后 idle 秒数, 实际等待秒数)。

    为什么不是取一次样就判：GetLastInputInfo 把自动化注入的真实输入也算进去
    （mouse_event / keybd_event 会归零；SetCursorPos 和合成 WM_* 消息不会，离线
    实测）。上一步 UI 签到刚点完/按过 Alt，瞬时取样必然误判成「主人在用」。
    等一会儿（最多 max_wait_s）自己的输入就滑出窗口；真有人在用时输入事件会
    持续把 idle 压回去，等不到就让位。
    """
    t0 = time.monotonic()
    while True:
        idle = idle_seconds()
        if idle >= quiet_s:
            return True, idle, time.monotonic() - t0
        waited = time.monotonic() - t0
        if waited >= max_wait_s:
            return False, idle, waited
        time.sleep(min(IDLE_POLL_S, max_wait_s - waited))


def proc_running(name: str) -> bool:
    """tasklist 自检进程是否在跑；不依赖 forensics_lobster_windows（其模块级
    读 LOCALAPPDATA，在本机部分执行环境为空会 ImportError，2026-12-01 实测）。"""
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq " + name, "/FO", "CSV", "/NH"],
            capture_output=True, timeout=20).stdout.decode("utf-8", "ignore")
    except (subprocess.SubprocessError, OSError):
        return False
    return name.lower() in out.lower()


def log(m: str) -> None:
    s = time.strftime("%H:%M:%S") + " " + m
    try:
        with open(LOGDIR / "ac2_autocheckin.log", "a", encoding="utf-8") as f:
            f.write(s + "\n")
    except OSError:
        pass
    print(s, flush=True)


def today() -> str:
    return time.strftime("%Y-%m-%d")


def _user_dir(env_name: str) -> Path | None:
    """按环境变量解析用户目录，变量缺失时退回 %USERPROFILE% 的标准布局。

    以前这里写死 C:\\Users\\Hunter\\...，换台机器必然 WinError 2。
    返回 None 表示既没有该环境变量也没有 USERPROFILE —— 上层给出明确错误。
    """
    raw = os.environ.get(env_name)
    if raw:
        return Path(raw)
    home = os.environ.get("USERPROFILE")
    if not home:
        return None
    sub = {"LOCALAPPDATA": ("AppData", "Local"),
           "APPDATA": ("AppData", "Roaming")}.get(env_name)
    return Path(home).joinpath(*sub) if sub else Path(home)


def exe_candidates() -> list[Path]:
    out: list[Path] = []
    local = _user_dir("LOCALAPPDATA")
    if local:
        out.append(local / "Programs" / "AutoClaw2" / "AutoClaw2.exe")
    roaming = _user_dir("APPDATA")
    if roaming:
        out.append(roaming / "AutoClaw2" / "AutoClaw2.exe")
    return out


def client_exe() -> tuple[Path | None, list[Path]]:
    """返回 (存在的客户端路径 | None, 所有尝试过的候选路径)。"""
    cands = exe_candidates()
    for p in cands:
        if p.is_file():
            return p, cands
    return None, cands


MARKER_KEYS = (b"autoPopupDate", b"zwork.checkin.records", b"zwork.checkin")


def marker_keys_known() -> bool:
    """本地 leveldb 里是否还留有签到键（旧版本/其他机器）。

    2.6.x 实测一个都没有：没有键就说明本地标记不可能出现，冷启动后不必空等
    90s 轮询，只留 20s 让领取动画走完。
    """
    for ldb in ldb_dirs():
        for p in ldb.iterdir():
            if not p.is_file() or p.suffix not in (".log", ".ldb"):
                continue
            try:
                data = p.read_bytes()
            except OSError:
                continue
            for key in MARKER_KEYS:
                if key in data or key.decode().encode("utf-16-le") in data:
                    return True
    return False


def ldb_dirs() -> list[Path]:
    """AutoClaw2 账号分区 leveldb；目录不存在时返回空列表（不抛异常）。"""
    roaming = _user_dir("APPDATA")
    if not roaming:
        return []
    base = roaming / "AutoClaw-official" / "Partitions"
    out = []
    if base.is_dir():
        for ls in base.rglob("Local Storage"):
            ldb = ls / "leveldb"
            if ldb.is_dir() and "zwork-account" in ls.parent.name:
                out.append(ldb)
    return out


def popup_date_today() -> bool:
    """在 zwork-account 分区 leveldb 里找当日签到记录（只对旧版本有效）。

    编码实测（2026-12-01）：新写入在 .log（WAL，不压缩）里是明文，可搜
    autoPopupDate 字面量；但 .ldb 块经 Snappy 压缩，字面量会被拆散——改用
    「zwork.checkin.records 键命中 → 后窗内找日期」兜底（probe 实证可行）。
    两种编码（UTF-8 / UTF-16LE）都扫。

    2026-12-19：2.6.x 客户端已不再写这些键（整目录 ASCII+UTF-16LE 扫描为 0），
    本函数返回 False 只代表「本地没有标记」，不再等于「今天没领」。调用方
    必须按 launched/already_running_unverified 如实上报，到账以积分明细采集为准。"""
    pats = [
        ("autoPopupDate".encode("utf-8"), "utf-8", 220),
        ("autoPopupDate".encode("utf-16-le"), "utf-16-le", 220),
        ("zwork.checkin.records".encode("utf-8"), "utf-8", 700),
        ("zwork.checkin.records".encode("utf-16-le"), "utf-16-le", 700),
    ]
    for ldb in ldb_dirs():
        for p in ldb.iterdir():
            if not p.is_file() or p.suffix not in (".log", ".ldb"):
                continue
            try:
                data = p.read_bytes()
            except OSError:
                continue
            for pat, enc, win in pats:
                start = 0
                while True:
                    i = data.find(pat, start)
                    if i < 0:
                        break
                    dec = data[i:i + win].decode(enc, errors="replace").replace("\x00", "")
                    for d in DATE_RE.findall(dec):
                        if d == today():
                            return True
                    start = i + len(pat)
    return False


def kill_tree(pid: int) -> None:
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, timeout=20)
        log(f"closed own instance pid={pid}")
    except (subprocess.SubprocessError, OSError) as e:
        log(f"close failed: {e}")


def plan_blocked_reason() -> str:
    """checkin-plan.yaml 是否停用 AutoClaw 2.0（计划项 id=autoclaw2）。

    计划自 2026-12-19 起是唯一的停用机制（旧的 logs\\ac2_autocheckin_off.txt
    临时开关已收回）：每次运行现读，读不到就按启用处理，绝不因为计划文件
    有问题而阻断正常签到。
    """
    try:
        sys.path.insert(0, str(ROOT))
        from agent_credit import plan
        return plan.blocked_reason("autoclaw2") or ""
    except Exception as exc:  # noqa: BLE001 - 计划读不到不阻断正常签到
        log(f"checkin-plan unavailable: {exc}")
        return ""


def main() -> int:
    result = {"date": today(), "status": "", "detail": ""}
    blocked = plan_blocked_reason()
    if blocked:
        result["status"] = "disabled"
        result["detail"] = blocked
        log(f"checkin plan: {blocked}; skip (no AutoClaw2 launched)")
        _write(result)
        return 0
    # 2026-12-29：拉起前先读一次本机当日已领标记。标记由客户端在领取时写入本机
    # 分区 leveldb，实例关掉后仍在——有了它再冷启动一次不会有第二次领取，只会白等
    # 一轮（链路重跑、上一轮刚签完就关了窗口、主人手动签过又退出都会命中）。
    # 跨机器已领读不到：标记只落本机，服务端 checkin/card 要 X-Auth-Sign（token 是
    # safeStorage 加密），按 research/SAFETY.md 不走外部直调；那种情况仍按
    # launch → 明细采集复核，这里不假装能判。
    already = popup_date_today()
    if already:
        running = proc_running(PROC)
        result["status"] = "already_running" if running else "already"
        result["detail"] = ("本机客户端当日已领（leveldb 有今日标记），未再拉起"
                            + ("；2.0 实例仍在运行" if running else "；实例已关闭"))
        log("local marker says claimed today; skip launch (running=%s)" % running)
        _write(result)
        return 0
    if proc_running(PROC):
        # 2026-12-09：不能无条件假设「在跑=已领」。跨夜常开的实例零点后不会
        # 重新触发 on_login 自动领取（今天主人就是 00:48 手动开才领到）。
        # 只读查 leveldb 当日 autoPopupDate：已领就确认；未领则报 needs_attention
        # 让日志/看板看得见，绝不擅自杀主人开着的实例去重启领取。
        result["status"] = "already_running_unverified"
        result["detail"] = (
            "进程在跑；本地没有今日签到标记（2.6.x 已不再落盘 autoPopupDate/"
            "zwork.checkin.records）。不重启主人实例，是否到账由链路末尾的"
            "AutoClaw 积分明细采集核对")
        log("AutoClaw2 already running; today's local marker=absent")
        _write(result)
        return 0
    # 2026-12-09：旧阈值 60s 太保守——主人凌晨常在用电脑（idle=0~13s），
    # 历史 8 次全部 deferred_busy、0 次真正领过，等于这条自动路线形同虚设。
    # 放宽到 8s：只在真正敲键/动鼠标的那一刹那让位，不再整分钟放弃。
    # 2026-12-19：8s 仍不够——上一步 UI 签到的真实点击/按键（mouse_event /
    # keybd_event）会把 idle 打到 0~7s，取一次样就判等于永远命中让位。
    # 改成等到连续 8s 无输入（最多 60s）。
    # 启动改最小化（STARTF_USESHOWWINDOW+SW_MINIMIZE），避免弹窗抢焦点打扰。
    quiet, idle, waited = wait_for_owner_idle()
    if not quiet:
        result["status"] = "deferred_busy"
        result["detail"] = f"idle={idle}s（等了 {int(waited)}s 仍有键鼠输入）"
        log(f"owner active (idle={idle}s after {int(waited)}s wait), deferred to next trigger")
        _write(result)
        return 3
    if waited >= 1:
        log(f"idle gate: waited {int(waited)}s for continuous {IDLE_QUIET_S}s quiet (idle={idle}s)")

    exe, candidates = client_exe()
    if exe is None:
        tried = " ; ".join(str(p) for p in candidates) or "（LOCALAPPDATA/APPDATA/USERPROFILE 均不可用）"
        result["status"] = "not_installed"
        result["detail"] = f"未找到 AutoClaw2.exe；已尝试: {tried}"
        log("client not found, skip: " + tried)
        _write(result)
        return 1

    log(f"launching {exe} (idle={idle}s, minimized)")
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = 6  # SW_MINIMIZE
    try:
        proc = subprocess.Popen([str(exe)], close_fds=True, startupinfo=startup)
    except OSError as exc:
        result["status"] = "launch_failed"
        result["detail"] = f"启动 {exe} 失败: {exc}"
        log(result["detail"])
        _write(result)
        return 1
    my_pid = int(proc.pid)
    t0 = time.time()
    claimed = False
    # 2.6.x 不再写本地标记：本地连签到键都没有时不必空等 90s，只留 20s 让领取
    # 动画走完；有键（旧版本/其他机器）才按原预算轮询 autoPopupDate。
    budget = POLL_TIMEOUT_S if marker_keys_known() else 20
    while time.time() - t0 < budget:
        time.sleep(min(POLL_STEP_S, max(0.0, budget - (time.time() - t0))))
        if not proc_running(PROC):
            log("process vanished before claim settled")
            break
        if popup_date_today():
            claimed = True
            log(f"autoPopupDate=={today()} seen after {int(time.time() - t0)}s")
            break
    time.sleep(3.0)  # 让领奖弹窗/动画走完再关
    kill_tree(my_pid)
    if claimed:
        result["status"] = "claimed"
        result["detail"] = f"settle seen in {int(time.time() - t0)}s"
    else:
        # 没有本地标记 ≠ 没领到：2.6.x 已不再落盘，这里如实报「已启动、待复核」，
        # 不谎报 uncertain，也不让链路把这种情况当故障。
        result["status"] = "launched"
        result["detail"] = (f"已启动并等待 {int(time.time() - t0)}s 后关闭；本版客户端不落"
                            f"本地签到标记，到账以链路末尾 AutoClaw 积分明细采集为准")
        log("launched; local marker absent (2.6.x), verification deferred to credits capture")
    _write(result)
    return 0


def _write(result: dict) -> None:
    result["at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException:
        import traceback
        log("EXCEPTION:\n" + traceback.format_exc())
        raise SystemExit(1)
