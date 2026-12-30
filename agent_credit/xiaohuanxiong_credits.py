#!/usr/bin/env python3
"""商汤小浣熊积分明细解析（只读 UI 采集 → 台账载荷）。

数据来源：scripts/xiaohuanxiong_credits_ui_capture.ps1 读到的控件名
（logs/xiaohuanxiong_credits_capture.json）。走 research/SAFETY.md 允许路线 3
（客户端自身界面）：只点「可用积分」展开明细，绝不点领取/签到/兑换。

口径（2026-12-29 按真实明细校准，替换 12-11 的旧假设）：

  明细是「标题行 / 时间行 / 金额行」三行一组，共认出四类：
    到账   每日积分领取（新版文案）或 每日积分发放（旧版文案）
           YYYY-MM-DD HH:MM · 有效期 7 天
           +300
    到期   每日积分到期清零
           YYYY-MM-DD HH:MM · MM-DD 发放
           −104
    消耗   任务消耗 · {标题} · {N} 次对话 YYYY-MM-DD HH:MM −196   ← 单行
  另有两种页面级数字：当前「可用积分」与「积分构成」四桶（每日额度/每月额度/
  奖励积分/加油包，单位积分）。

  重要：明细**不给逐笔余额**，页面只有当前可用积分。所以这里不造「余额」字段，
  只用「积分构成」+ 逐笔到账做交叉校验：活着的每日批次合计不能超过每日额度桶，
  四个桶之和必须等于可用积分，否则整笔拒绝落账（宁可不写，不写错）。

  落账语义（apply_payload）：
    entries       = 仍有效的每日批次（逐笔，带到期日）+ 页面汇总桶的补差条目
                    （每月额度/奖励积分/加油包不给逐笔到期日，按桶记，expires=None）
    credit_events = 明细逐条事件（kind=earn/spend/expire，amount 带符号，append-only），
                    「签到到账」与「消耗/到期清零」分开存，滚出明细窗口也不丢历史。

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
import hashlib
import json
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from . import ledger, trace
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
# 采集失败后的重试（2026-12-30：页面/明细异步渲染，一次没点到入口不代表采不到）
CAPTURE_RETRIES = 2
CAPTURE_RETRY_GAP = 8
# 页面写「有效期 7 天」= 含领取当天共 7 个自然日，清零落在第 7 天 23:59。
# 实测：12-22 发放 → 「2026-12-28 23:59 · 12-22 发放」清零，所以到期日 = 发放日 + 6。
EXPIRY_OFFSET_DAYS = 6

EARN_HEADS = ("每日积分领取", "每日积分发放")
EXPIRE_HEAD = "每日积分到期清零"
# 时间行：新版「有效期 7 天」；旧版/网页版「有效期至 MM-DD 24:00」也留着
RE_EARN_LINE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})\s+(?P<time>\d{2}:\d{2})\s*[·•]\s*有效期\s*7\s*天$")
RE_EARN_LINE_OLD = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})\s+00:00\s*[·•]\s*有效期至\s+"
    r"(?P<mm>\d{2})-(?P<dd>\d{2})\s+24:00$")
RE_EXPIRE_LINE = re.compile(
    r"^(?P<date>\d{4}-\d{2}-\d{2})\s+(?P<time>\d{2}:\d{2})\s*[·•]\s*"
    r"(?P<batch>\d{2}-\d{2})\s*发放$")
RE_EARN_AMOUNT = re.compile(r"^[+＋]\s*(?P<amount>\d{1,6})$")
RE_SPEND_AMOUNT = re.compile(r"^[−\-－]\s*(?P<amount>\d{1,7})$")
# 「任务消耗 · 空调选购调研 · 6 次对话 2026-12-21 22:46 −1309」
RE_TASK_SPEND = re.compile(
    r"^任务消耗\s*·\s*(?P<title>.+?)\s*·\s*(?P<dialogues>\d+)\s*次对话\s*"
    r"(?P<date>\d{4}-\d{2}-\d{2})\s+(?P<time>\d{2}:\d{2})\s*[−\-－]\s*(?P<amount>\d{1,7})$")
RE_BALANCE_KV = re.compile(r"^可用积分\s*[:：]?\s*(?P<value>[\d,]+)$")
RE_NUMBER = re.compile(r"^[\d,]+$")
RE_DATETIME_PREFIX = re.compile(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}")
COMPOSITION_LABELS = (("daily", "每日额度"), ("monthly", "每月额度"),
                      ("bonus", "奖励积分"), ("pack", "加油包"))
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


def _to_int(token: str) -> int | None:
    digits = str(token or "").replace(",", "").strip()
    return int(digits) if digits.isdigit() else None


def _expires_iso(granted: date, mm: str | None = None, dd: str | None = None) -> str | None:
    """到期日：显式给了 MM-DD 就用它（跨年顺延），否则按「有效期 7 天」推算。"""
    if mm and dd:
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
    return (granted + timedelta(days=EXPIRY_OFFSET_DAYS)).isoformat()


def _value_after(lines: list[str], label: str) -> int | None:
    """标签后紧跟的数字名（页面把「每日额度」「2100」「积分」拆成三个控件）。"""
    for idx, line in enumerate(lines):
        if line != label:
            continue
        for nxt in lines[idx + 1: idx + 4]:
            if RE_NUMBER.match(nxt):
                return _to_int(nxt)
    return None


def parse_names(names: list[str]) -> dict[str, Any]:
    """把控件名解析成 {earn, spend, balance, composition, unparsed, reasons}。

    只认真实明细里出现过的四类排版；其余一律不猜（进 unparsed 带原因）。
    明细不给逐笔余额，所以这里也没有 per-entry balance 字段。
    """
    lines = [str(n).strip() for n in names or [] if str(n).strip()]
    earn: list[dict[str, Any]] = []
    spend: list[dict[str, Any]] = []
    unparsed: list[dict[str, Any]] = []
    balances: list[int] = []
    seen_earn: set[tuple[str, str, int]] = set()
    seen_spend: set[tuple[str, str, int, str]] = set()

    def note_unparsed(raw: list[str], reason: str) -> None:
        if len(unparsed) < UNPARSED_LIMIT:
            unparsed.append({"raw": [r for r in raw if r], "reason": reason})

    i = 0
    while i < len(lines):
        line = lines[i]

        m_bal = RE_BALANCE_KV.match(line)
        if m_bal:
            value = _to_int(m_bal.group("value"))
            if value is not None:
                balances.append(value)
            i += 1
            continue

        m_task = RE_TASK_SPEND.match(line)
        if m_task:
            at = f"{m_task.group('date')} {m_task.group('time')}"
            amount = int(m_task.group("amount"))
            key = (at, "任务消耗", amount, m_task.group("title"))
            if key not in seen_spend:
                seen_spend.add(key)
                spend.append({
                    "kind": "spend",
                    "type": "任务消耗",
                    "occurred_at": m_task.group("date"),
                    "time": m_task.group("time"),
                    "amount": -amount,
                    "title": m_task.group("title"),
                    "dialogues": int(m_task.group("dialogues")),
                    "raw": [line],
                })
            i += 1
            continue

        if line in EARN_HEADS or line == EXPIRE_HEAD:
            time_line = lines[i + 1] if i + 1 < len(lines) else ""
            amount_line = lines[i + 2] if i + 2 < len(lines) else ""
            if line == EXPIRE_HEAD:
                m_line = RE_EXPIRE_LINE.match(time_line)
                if not m_line:
                    note_unparsed([line, time_line], "清零条目缺「日期 时间 · MM-DD 发放」行")
                    i += 1
                    continue
                m_amt = RE_SPEND_AMOUNT.match(amount_line)
                if not m_amt:
                    note_unparsed([line, time_line, amount_line], "清零条目缺「−金额」行")
                    i += 2
                    continue
                at = f"{m_line.group('date')} {m_line.group('time')}"
                amount = int(m_amt.group("amount"))
                key = (at, EXPIRE_HEAD, amount, m_line.group("batch"))
                if key not in seen_spend:
                    seen_spend.add(key)
                    spend.append({
                        "kind": "expire",
                        "type": EXPIRE_HEAD,
                        "occurred_at": m_line.group("date"),
                        "time": m_line.group("time"),
                        "amount": -amount,
                        "batch": f"{m_line.group('batch')} 发放",
                        "raw": [line, time_line, amount_line],
                    })
                i += 3
                continue

            m_line = RE_EARN_LINE.match(time_line) or RE_EARN_LINE_OLD.match(time_line)
            if not m_line:
                note_unparsed([line, time_line], "到账条目缺「日期 时间 · 有效期…」行")
                i += 1
                continue
            m_amt = RE_EARN_AMOUNT.match(amount_line)
            if not m_amt:
                note_unparsed([line, time_line, amount_line], "到账条目缺「+金额」行")
                i += 2
                continue
            try:
                granted = date.fromisoformat(m_line.group("date"))
            except ValueError:
                note_unparsed([line, time_line], "到账日期不是合法日期")
                i += 3
                continue
            amount = int(m_amt.group("amount"))
            clock = m_line.groupdict().get("time") or "00:00"
            expires = _expires_iso(granted, m_line.groupdict().get("mm"), m_line.groupdict().get("dd"))
            key = (granted.isoformat(), clock, amount)
            if key not in seen_earn:
                seen_earn.add(key)
                earn.append({
                    "kind": "earn",
                    "type": line,
                    "granted_at": granted.isoformat(),
                    "time": clock,
                    "amount": amount,
                    "expires_at": expires,
                    "raw": [line, time_line, amount_line],
                })
            i += 3
            continue

        # 只把「像是明细行却没认出来」的碎片留痕（孤立金额/时间行、任务消耗异形），
        # 页面标题、FAQ、构成标签这类文案不算漏认。
        if RE_EARN_AMOUNT.match(line) or RE_SPEND_AMOUNT.match(line):
            note_unparsed([line], "孤立金额行（前面缺标题/时间行）")
        elif RE_DATETIME_PREFIX.match(line):
            note_unparsed([line], "孤立时间行（前面缺标题行）")
        elif line.startswith("任务消耗"):
            note_unparsed([line], "任务消耗条目排版未识别")
        i += 1

    # 余额：页面把「可用积分」和数字拆成两个控件；也兼容「可用积分: 9,188」单控件
    if not balances:
        value = _value_after(lines, "可用积分")
        if value is not None:
            balances.append(value)
    composition: dict[str, int] = {}
    for key, label in COMPOSITION_LABELS:
        value = _value_after(lines, label)
        if value is not None:
            composition[key] = value

    reasons: list[str] = []
    if len(set(balances)) > 1:
        reasons.append(f"「可用积分」出现多个不同值 {sorted(set(balances))}，取不了准数")
    if not earn:
        reasons.append("没匹配到任何「每日积分领取/发放 + 有效期 + 金额」条目（明细未展开或改版）")
    return {
        "earn": earn,
        "spend": spend,
        "balance": balances[0] if len(set(balances)) == 1 else None,
        "composition": composition,
        "unparsed": unparsed,
        "unparsed_total": len(unparsed),
        "reasons": reasons,
    }


def build_payload(capture: dict[str, Any]) -> dict[str, Any]:
    """采集结果 → 明细载荷。sync_ready=true 表示解析口径已按真实明细校准。"""
    parsed = parse_names(capture.get("names") or [])
    return {
        "account": ACCOUNT,
        "source": "ui-detail",
        "capture_status": capture.get("status"),
        "captured_at": capture.get("captured_at"),
        "panel_open": bool(capture.get("panel_open")),
        "balance": parsed["balance"],
        "composition": parsed["composition"],
        "earn": parsed["earn"],
        "spend": parsed["spend"],
        "unparsed": parsed["unparsed"],
        "unparsed_total": parsed["unparsed_total"],
        "reasons": parsed["reasons"],
        "sync_ready": True,
    }


def _event_id(event: dict[str, Any]) -> str:
    raw = "|".join(str(event.get(k) or "") for k in
                   ("kind", "occurred_at", "time", "amount", "type", "title", "batch"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _events_of(payload: dict[str, Any]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for e in payload.get("earn") or []:
        item = {"kind": "earn", "type": e["type"], "occurred_at": e["granted_at"],
                "time": e.get("time") or "00:00", "amount": int(e["amount"]),
                "expires_at": e.get("expires_at")}
        item["id"] = _event_id(item)
        events.append(item)
    for s in payload.get("spend") or []:
        item = {"kind": s["kind"], "type": s["type"], "occurred_at": s["occurred_at"],
                "time": s.get("time") or "00:00", "amount": int(s["amount"])}
        for key in ("title", "dialogues", "batch"):
            if s.get(key) is not None:
                item[key] = s[key]
        item["id"] = _event_id(item)
        events.append(item)
    return events


def _bucket_entry(source: str, amount: int, note: str) -> dict[str, Any]:
    return {
        "id": f"{ACCOUNT}-bucket-{source}",
        "amount": int(amount),
        "remaining": int(amount),
        "granted_at": None,
        "expires_at": None,
        "source": source,
        "expiry_basis": "unknown",
        "status": "active",
        "used": 0,
        "note": note,
    }


def apply_payload(data: dict[str, Any], payload: dict[str, Any],
                  on: date | None = None) -> dict[str, Any]:
    """把明细载荷写进台账（对账语义：不记签到、不动连签）。

    entries 由「仍有效的每日批次（逐笔）」+「页面汇总桶（补差）」构成，两者合计
    必须等于页面「可用积分」，否则整笔拒绝（不写猜的数字）。逐笔事件另外
    append-only 进 credit_events，签到到账与消耗/到期清零分栏存放。
    """
    on = on or ledger.today()
    balance = payload.get("balance")
    if not isinstance(balance, int) or isinstance(balance, bool):
        raise ValueError(f"明细没读到「可用积分」（balance={balance!r}），拒绝落账")
    st = ledger.state(data, ACCOUNT)
    before = ledger.remaining(data, ACCOUNT, on)

    entries: list[dict[str, Any]] = []
    alive_daily = 0
    for e in payload.get("earn") or []:
        granted = date.fromisoformat(e["granted_at"])
        expires = e.get("expires_at") or _expires_iso(granted)
        if expires and date.fromisoformat(expires) < on:
            continue  # 已过期的批次不进活条目（明细里仍作为事件留痕）
        digest = hashlib.sha1(
            f"{ACCOUNT}|{e['granted_at']}|{e.get('time')}|{e['amount']}|{expires}".encode("utf-8")
        ).hexdigest()[:10]
        entries.append({
            "id": f"{ACCOUNT}-{e['granted_at']}-ui-{digest}",
            "amount": int(e["amount"]),
            "remaining": int(e["amount"]),
            "granted_at": e["granted_at"],
            "expires_at": expires,
            "source": e["type"],
            "expiry_basis": "server" if e.get("expires_at") else "derived",
            "status": "active",
            "used": 0,
        })
        alive_daily += int(e["amount"])

    composition = payload.get("composition") or {}
    daily_total = composition.get("daily")
    if isinstance(daily_total, int):
        residual = daily_total - alive_daily
        if residual < 0:
            raise ValueError(
                f"明细矛盾：仍有效每日批次合计 {alive_daily} > 每日额度桶 {daily_total}，拒绝落账")
        if residual > 0:
            entries.append(_bucket_entry("每日额度（汇总补差）", residual,
                                        "页面汇总大于可见批次合计：明细只展示近期，差额按桶记"))
    for key, label in (("monthly", "每月额度"), ("bonus", "奖励积分"), ("pack", "加油包")):
        value = composition.get(key)
        if isinstance(value, int) and value > 0:
            entries.append(_bucket_entry(label, value, "页面积分构成：不给逐笔到期日，按桶记"))

    total = sum(int(e["remaining"]) for e in entries
                if not e.get("expires_at") or date.fromisoformat(e["expires_at"]) >= on)
    if total != balance:
        raise ValueError(
            f"明细与构成对不上：entries 合计 {total} ≠ 页面可用积分 {balance}，拒绝落账")

    st["entries"] = entries
    st["composition"] = composition
    st["balance_at_capture"] = balance
    st["detail_captured_at"] = payload.get("captured_at")
    # 事件 append-only：明细窗口会滚动，滚出去的历史靠这里保留
    known = {e.get("id") for e in st.get("credit_events") or []}
    events = list(st.get("credit_events") or [])
    for item in _events_of(payload):
        if item["id"] not in known:
            known.add(item["id"])
            events.append(item)
    events.sort(key=lambda e: (e.get("occurred_at") or "", e.get("time") or ""))
    st["credit_events"] = events
    active = sum(1 for e in entries if int(e["remaining"]) > 0
                 and (not e.get("expires_at") or date.fromisoformat(e["expires_at"]) >= on))
    return {"before": before, "after": ledger.remaining(data, ACCOUNT, on),
            "entries": active, "events": len(events)}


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


def capture(launch_if_needed: bool = True, wait: int = 45,
            retries: int = CAPTURE_RETRIES) -> dict[str, Any]:
    """跑一次只读采集，落盘并返回采集结果（status/names/panel_open…）。

    失败（pending/notfound/blocked）按 CAPTURE_RETRY_GAP 秒间隔重试 retries 次：
    2026-12-30 实测页面/明细是异步渲染的，一次没点到入口不代表采不到。空闲闸门
    每次重试前都复查——主人回来用电脑就立刻让位（busy_owner），不抢前台。
    """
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

    payload: dict[str, Any] = {}
    for attempt in range(int(retries) + 1):
        if attempt:
            time.sleep(CAPTURE_RETRY_GAP)
        idle = _idle_seconds()
        if idle < MIN_IDLE_SECONDS:
            payload = {"status": "busy_owner",
                       "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                       "detail": f"主人在用电脑（idle={idle}s），本轮不采集、不抢前台",
                       "names": []}
            log(payload["detail"])
            _write_capture(payload)
            break

        # 每轮都先删旧结果：脚本中途崩掉不写 OutFile 时，不能拿上一轮的 ok 冒充
        CAPTURE.unlink(missing_ok=True)
        cmd = PS + ["-File", str(SCRIPT_CAPTURE), "-OutFile", str(CAPTURE),
                    "-ProcessMatch", "|".join(PROC_NAMES), "-WaitSeconds", str(int(wait))]
        rc, _out = trace.stream(cmd, label="xiaohuanxiong_credits", timeout=int(wait) + 60,
                                cwd=str(ROOT))
        payload = _read_capture_file()
        if payload is None:
            payload = {"status": "failed",
                       "captured_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                       "detail": f"采集脚本没写出结果（rc={rc}）", "names": []}
            _write_capture(payload)
        if str(payload.get("status")) == "ok":
            break
        if attempt < int(retries):
            log(f"采集未成功（{payload.get('status')}）：{payload.get('detail')}；"
                f"{CAPTURE_RETRY_GAP}s 后重试 {attempt + 1}/{retries}")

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
           f"可用积分：{payload.get('balance')}   积分构成：{payload.get('composition')}",
           ""]
    earn = payload.get("earn") or []
    out.append(f"到账 {len(earn)} 笔（每日积分）：")
    for e in earn:
        out.append(f"  + {e['granted_at']} {e.get('time')}  +{e['amount']}  到期 {e.get('expires_at')}")
    spend = payload.get("spend") or []
    out.append(f"消耗/到期清零 {len(spend)} 笔：")
    for s in spend:
        extra = s.get("title") or s.get("batch") or ""
        out.append(f"  - {s['occurred_at']} {s.get('time')}  {s['amount']}  "
                   f"{s['type']}{('（' + extra + '）') if extra else ''}")
    if payload.get("unparsed"):
        out.append(f"未识别行 {payload.get('unparsed_total')} 条：")
        for u in payload["unparsed"][:8]:
            out.append(f"  ? {' / '.join(u['raw'])[:110]}  ← {u['reason']}")
    for reason in payload.get("reasons") or []:
        out.append(f"注意：{reason}")
    return "\n".join(out)


def _fresh_capture_exists() -> bool:
    data = _read_capture_file() or {}
    return (str(data.get("status")) == "ok"
            and str(data.get("captured_at") or "")[:10] == date.today().isoformat())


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

    # 对账入口自己保证「今天的数据」：没新鲜采集就现场采一次（主人在用则让位，
    # 采集内部有 idle 闸门），不把「昨天明细」当今天写进台账。
    if args.capture or (args.ledger and not args.allow_stale and not _fresh_capture_exists()):
        capture(launch_if_needed=not args.no_launch)
    data = load_capture(fresh_only=not args.allow_stale)
    payload = build_payload(data)

    if args.ledger:
        print(json.dumps({"ui_detail": payload}, ensure_ascii=False))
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
