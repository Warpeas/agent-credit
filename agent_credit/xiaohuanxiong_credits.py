#!/usr/bin/env python3
"""商汤小浣熊积分明细解析（只读 UI 采集 → 台账载荷骨架）。

数据来源：scripts/xiaohuanxiong_credits_ui_capture.ps1 读到的控件名
（logs/xiaohuanxiong_credits_capture.json）。走 research/SAFETY.md 允许路线 3
（客户端自身界面）：只点「可用积分: N」展开明细，绝不点领取/签到/兑换。

口径（严格按 2026-12-11 起 ui_claim_xiaohuanxiong.ps1 已实测的排版，不猜未知字段）：

  * 一条「到账」= 三行一组：
        每日积分发放
        YYYY-MM-DD 00:00 · 有效期至 MM-DD 24:00
        +300
    到期日取「有效期至」的 MM-DD，年份按发放日推（跨年顺延一年）。
  * 余额 = 控件名「可用积分: N」。
  * 消耗/任务扣减的排版**尚未验证**：这里一律不解析（spend 恒为空），
    认不出的候选行进 unparsed 并带原因，绝不用余额倒推、也不猜类型。
  * 载荷带 sync_ready=false：解析校准前 checkin.sync 会拒绝写入台账；
    catalog 侧同时标了 sync_enabled: false，默认对账轮根本不跑它。

用法：
  python -m agent_credit.xiaohuanxiong_credits            # 人读
  python -m agent_credit.xiaohuanxiong_credits --json     # 全量 JSON
  python -m agent_credit.xiaohuanxiong_credits --ledger   # 对账载荷（单行 JSON）
  python -m agent_credit.xiaohuanxiong_credits --capture  # 先跑一次只读采集
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes as wt
import json
import re
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from . import trace
from .apps import find_exe, launch
from .paths import LOG_DIR
# 与签到收尾同一套「进程枚举 / 主窗口判定 / 只杀本次新拉起实例」
from .ui_claim import RECIPES, _has_main_window, _kill_tree, _proc_pids

ROOT = Path(__file__).resolve().parent.parent
ACCOUNT = "xiaohuanxiong"
CAPTURE = LOG_DIR / "xiaohuanxiong_credits_capture.json"
SCRIPT_CAPTURE = ROOT / "scripts" / "xiaohuanxiong_credits_ui_capture.ps1"
PROC_NAMES = RECIPES[ACCOUNT]["process"]
PS = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden"]
# 主人在敲键/动鼠标时不抢前台（与 autoclaw_credits_ui_capture2.py 同一个阈值）
MIN_IDLE_SECONDS = 8

EARN_HEAD = "每日积分发放"
# 「2026-12-29 00:00 · 有效期至 01-04 24:00」——分隔符实测是「·」，也容忍「•」
RE_ENTRY_LINE = re.compile(
    r"^(?P<granted>\d{4}-\d{2}-\d{2})\s+00:00\s*[·•]\s*有效期至\s+"
    r"(?P<mm>\d{2})-(?P<dd>\d{2})\s+24:00$")
# 「+300」（到账方向带加号；消耗方向未验证，因此只认加号）
RE_AMOUNT = re.compile(r"^\+\s*(?P<amount>\d{1,6})$")
RE_BALANCE = re.compile(r"^可用积分\s*[:：]?\s*(?P<value>[\d,]+)$")
# 看起来像明细行、但没被上面任何一条规则认出来的：收进 unparsed 供校准
CANDIDATE_HINTS = ("发放", "消耗", "扣减", "到期", "有效期", "签到", "兑换", "退回", "积分")
UNPARSED_LIMIT = 40


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _idle_seconds() -> int:
    """键盘鼠标空闲秒数：主人在用时采集主动让位。"""
    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

    li = _LASTINPUTINFO()
    li.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(li)):
        return 999999
    tick = ctypes.windll.kernel32.GetTickCount()
    return int(((tick - li.dwTime) & 0xFFFFFFFF) / 1000)


def _expires_iso(granted: date, mm: str, dd: str) -> str | None:
    """把「有效期至 MM-DD 24:00」落成日期；跨年（01-04 对 12-29）顺延一年。"""
    try:
        candidate = date(granted.year, int(mm), int(dd))
    except ValueError:
        return None
    if candidate < granted:
        try:
            candidate = date(granted.year + 1, int(mm), int(dd))
        except ValueError:
            return None
    return candidate.isoformat()


def parse_names(names: list[str]) -> dict[str, Any]:
    """把控件名解析成 {earn, spend, balance, unparsed, reasons}。

    只认「每日积分发放 / 日期行 / +金额」三行一组；其余一律不猜：
    认不出的候选行进 unparsed（带原因），spend 恒为空（排版未验证）。
    """
    lines = [str(n).strip() for n in names or [] if str(n).strip()]
    earn: list[dict[str, Any]] = []
    unparsed: list[dict[str, Any]] = []
    balances: list[int] = []
    seen: set[tuple[str, int, str | None]] = set()

    def note_unparsed(raw: list[str], reason: str) -> None:
        if len(unparsed) < UNPARSED_LIMIT:
            unparsed.append({"raw": [r for r in raw if r], "reason": reason})

    i = 0
    while i < len(lines):
        line = lines[i]
        m_bal = RE_BALANCE.match(line)
        if m_bal:
            digits = m_bal.group("value").replace(",", "")
            if digits.isdigit():
                balances.append(int(digits))
            i += 1
            continue
        if line == EARN_HEAD:
            granted_line = lines[i + 1] if i + 1 < len(lines) else ""
            amount_line = lines[i + 2] if i + 2 < len(lines) else ""
            m_date = RE_ENTRY_LINE.match(granted_line)
            if not m_date:
                note_unparsed([line, granted_line], "发放条目缺「日期 00:00 · 有效期至 MM-DD 24:00」行")
                i += 1
                continue
            m_amt = RE_AMOUNT.match(amount_line)
            if not m_amt:
                note_unparsed([line, granted_line, amount_line], "发放条目缺「+金额」行（可能是消耗排版，未验证）")
                i += 2
                continue
            try:
                granted = date.fromisoformat(m_date.group("granted"))
            except ValueError:
                note_unparsed([line, granted_line], "发放日期不是合法日期")
                i += 3
                continue
            amount = int(m_amt.group("amount"))
            expires = _expires_iso(granted, m_date.group("mm"), m_date.group("dd"))
            key = (granted.isoformat(), amount, expires)
            if key in seen:
                # 主窗口 + 独立窗口会各报一次同名控件：按「发放日+金额+到期日」去重
                i += 3
                continue
            seen.add(key)
            earn.append({
                "kind": "daily",
                "granted_at": granted.isoformat(),
                "time": "00:00",
                "amount": amount,
                "expires_at": expires,
                "source": EARN_HEAD,
                "raw": [line, granted_line, amount_line],
            })
            i += 3
            continue
        if line.startswith("+") or any(h in line for h in CANDIDATE_HINTS):
            note_unparsed([line], "未识别的明细行（排版未验证，不猜类型）")
        i += 1

    reasons: list[str] = []
    if len(set(balances)) > 1:
        reasons.append(f"「可用积分」出现多个不同值 {sorted(set(balances))}，取不了准数")
    if not earn:
        reasons.append("没匹配到任何「每日积分发放 / 有效期至 / +金额」三行组（明细未展开或改版）")
    return {
        "earn": earn,
        "spend": [],
        "spend_note": "消耗/任务扣减条目排版未验证，本版不解析（等真实明细校准）",
        "balance": balances[0] if len(set(balances)) == 1 else None,
        "unparsed": unparsed,
        "unparsed_total": len(unparsed),
        "reasons": reasons,
    }


def build_payload(capture: dict[str, Any]) -> dict[str, Any]:
    """采集结果 → 台账载荷。sync_ready=false 是给 checkin.sync 的硬闸门。"""
    parsed = parse_names(capture.get("names") or [])
    return {
        "account": ACCOUNT,
        "source": "ui-detail",
        "capture_status": capture.get("status"),
        "captured_at": capture.get("captured_at"),
        "panel_open": bool(capture.get("panel_open")),
        "balance": parsed["balance"],
        "earn": parsed["earn"],
        "spend": parsed["spend"],
        "spend_note": parsed["spend_note"],
        "unparsed": parsed["unparsed"],
        "unparsed_total": parsed["unparsed_total"],
        "reasons": parsed["reasons"],
        "sync_ready": False,
    }


def _write_capture(payload: dict[str, Any]) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    CAPTURE.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return CAPTURE


def _read_capture_file() -> dict[str, Any] | None:
    if not CAPTURE.exists():
        return None
    try:
        data = json.loads(CAPTURE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def capture(launch_if_needed: bool = True, wait: int = 45) -> dict[str, Any]:
    """跑一次只读采集，落盘并返回采集结果（status/names/panel_open…）。"""
    idle = _idle_seconds()
    if idle < MIN_IDLE_SECONDS:
        payload = {"status": "busy_owner", "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "detail": f"主人在用电脑（idle={idle}s），本轮不采集、不抢前台", "names": []}
        log(payload["detail"])
        _write_capture(payload)
        return payload

    if not SCRIPT_CAPTURE.is_file():
        raise SystemExit(f"缺少采集脚本 {SCRIPT_CAPTURE}")

    pids_before = _proc_pids(PROC_NAMES)
    launched = False
    if launch_if_needed and not _has_main_window(PROC_NAMES):
        if find_exe(ACCOUNT) is None:
            raise SystemExit("未找到小浣熊客户端（只读采集需要客户端窗口）")
        launch(ACCOUNT)
        launched = True
        log("已启动小浣熊客户端")
        time.sleep(2)

    CAPTURE.unlink(missing_ok=True)
    cmd = PS + ["-File", str(SCRIPT_CAPTURE), "-OutFile", str(CAPTURE),
                "-ProcessMatch", "|".join(PROC_NAMES), "-WaitSeconds", str(int(wait))]
    rc, _out = trace.stream(cmd, label="xiaohuanxiong_credits", timeout=int(wait) + 60,
                            cwd=str(ROOT))
    payload = _read_capture_file()
    if payload is None:
        payload = {"status": "failed", "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                   "detail": f"采集脚本没写出结果（rc={rc}）", "names": []}
        _write_capture(payload)

    if launched:
        # 只关本次拉起的实例；主人原本开着的客户端绝不动（差集为空就放弃）
        fresh = _proc_pids(PROC_NAMES) - pids_before
        if fresh:
            _kill_tree(fresh)
            payload["detail"] = str(payload.get("detail") or "") + "；已关闭本次启动的客户端"
    return payload


def load_capture(fresh_only: bool = True) -> dict[str, Any]:
    """读采集结果。新鲜度闸门：非今天的采集一律拒绝（防旧值当真值）。"""
    data = _read_capture_file()
    if data is None:
        raise SystemExit(f"capture not found: {CAPTURE}（先跑 --capture 或 scripts/xiaohuanxiong_credits.py --capture）")
    status = str(data.get("status") or "")
    if status != "ok":
        detail = str(data.get("detail") or status)
        raise SystemExit(f"capture status={status!r}，不可用：{detail}")
    if fresh_only:
        captured = str(data.get("captured_at") or "")[:10]
        if captured != date.today().isoformat():
            raise SystemExit(f"capture 不是今天的（{captured or '未知'}），拒绝用于对账/落账")
    return data


def format_text(payload: dict[str, Any]) -> str:
    out = [f"商汤小浣熊积分明细（只读 UI 采集 {payload.get('captured_at') or '未知'}）",
           f"余额（页面「可用积分」）：{payload.get('balance')}",
           ""]
    earn = payload.get("earn") or []
    out.append(f"到账（每日积分发放）{len(earn)} 笔：")
    for e in earn:
        out.append(f"  - {e['granted_at']} {e.get('time') or '00:00'}  +{e['amount']}"
                   f"  到期 {e.get('expires_at') or '未知'}")
    out.append(f"消耗：本版不解析（{payload.get('spend_note')}）")
    if payload.get("unparsed"):
        out.append(f"未识别行 {payload.get('unparsed_total')} 条（供校准）：")
        for u in payload["unparsed"][:10]:
            out.append(f"  ? {' / '.join(u['raw'])[:120]}  ← {u['reason']}")
    for reason in payload.get("reasons") or []:
        out.append(f"注意：{reason}")
    out.append("")
    out.append("台账写入：未接（sync_ready=false；校准后打开）")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    trace.init()
    ap = argparse.ArgumentParser(description="商汤小浣熊积分明细（只读 UI 采集解析）")
    ap.add_argument("--capture", action="store_true", help="先跑一次只读采集")
    ap.add_argument("--no-launch", action="store_true", help="采集时不启动客户端（只附加已在跑的）")
    ap.add_argument("--allow-stale", action="store_true", help="允许非今天的采集（仅查看）")
    ap.add_argument("--json", action="store_true", help="输出全量 JSON")
    ap.add_argument("--line", action="store_true", help="输出一行 JSON（余额 + 采集时刻）")
    ap.add_argument("--ledger", action="store_true", help="输出对账载荷（credits_command 约定）")
    args = ap.parse_args(argv)

    if args.capture:
        capture(launch_if_needed=not args.no_launch)
    data = load_capture(fresh_only=not args.allow_stale)
    payload = build_payload(data)

    if args.ledger:
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    if args.line:
        print(json.dumps({"balance": payload["balance"], "captured_at": payload["captured_at"]},
                         ensure_ascii=False))
        return 0
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1, default=str))
        return 0
    print(format_text(payload))
    return 0


if __name__ == "__main__":
    sys.exit(main())
