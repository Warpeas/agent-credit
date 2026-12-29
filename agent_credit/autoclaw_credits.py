#!/usr/bin/env python3
"""AutoClaw 积分明细解析（UI 采集 → 台账对账载荷）。

数据来源：scripts/autoclaw_credits_ui_capture2.py 的只读 UI 采集
（积分设置页 → 「获得」过滤 → 滚动 + 加载更多 → OCR 落盘
logs/autoclaw_credits_capture2.json）。属于 research/SAFETY.md 允许路线 3
（客户端自身界面），不碰任何改变状态的按钮。

口径（2026-11-10 实测）：
  * 每条发放流水 UI 自带到期时间（「{{date}} 到期」，精确到秒）；
    每日签到 200 = 发放后 7 天整过期（11-10 00:02 → 11-17 00:02:40）。
  * UI/接口都不给逐条剩余 → 用 FIFO 反推：consumed = Σ发放 - 当前余额，
    从最早到期开始整笔清零、到余数笔部分消耗（与项目烧卡顺序一致：
    全部 7 天内到期时，最早到期 = 最早发放）。
  * 台账 amount 记为估算的 remaining（source=sync），原始发放额保留在
    payload 的 grants_raw 里备查。

用法：
  python -m agent_credit.autoclaw_credits              # 人类可读
  python -m agent_credit.autoclaw_credits --json       # 全量 JSON
  python -m agent_credit.autoclaw_credits --line       # 一行 JSON（status_command 约定）
  python -m agent_credit.autoclaw_credits --ledger     # 对账载荷（credits_command）
  python -m agent_credit.autoclaw_credits --capture    # 无新鲜采集时先跑 UI 采集（手动用）
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOGDIR = ROOT / "logs"
CAPTURE = LOGDIR / "autoclaw_credits_capture2.json"
CAPTURE_SCRIPT = ROOT / "scripts" / "autoclaw_credits_ui_capture2.py"
ACCOUNT = "autoclaw"

RE_EXPIRY = re.compile(r"(\d{4}/\d{2}/\d{2})\s*(\d{1,2}[:：]\d{2}(?:[:：]\d{2})?)?\s*到\s*期")
RE_DATETIME = re.compile(r"(\d{4}/\d{2}/\d{2})\s*(\d{1,2}[:：]\d{2}(?:[:：]\d{2})?)?")
RE_AMOUNT = re.compile(r"^[+＋]?([0-9OolI１２３４５６７８９０,，]{1,9})$")
UI_WORDS = {"全部", "消耗", "获得", "积分明细", "积分", "返回", "通用", "记忆", "关于",
            "总积分", "奖励积分", "加载更多", "没有更多了", "刷新", "兑换码",
            # 左侧导航/标题栏噪声：会被误当成条目描述（2026-11-10 实测）
            "模型与API", "模型与 API", "Agent管理", "Agent 管理", "远程控制",
            "工具与连接", "Office插件", "Office 插件", "归档", "数据与隐私",
            "意见反馈", "AutoClaw"}

FULLWIDTH = str.maketrans("０１２３４５６７８９：，＋／", "0123456789:,+/")


def norm(s: str) -> str:
    return s.translate(FULLWIDTH).replace("O", "0").replace("o", "0").replace("l", "1").replace("I", "1")


def _to_int(digits: str) -> int | None:
    d = re.sub(r"[^0-9]", "", norm(digits))
    return int(d) if d else None


def _expiry_iso(text: str) -> str | None:
    m = RE_EXPIRY.search(norm(text))
    if not m:
        return None
    day = m.group(1).replace("/", "-")
    hhmmss = m.group(2) or "00:00"
    parts = hhmmss.split(":")
    while len(parts) < 3:
        parts.append("00")
    try:
        dt = datetime.strptime(f"{day} {'{:02d}:{:02d}:{:02d}'.format(int(parts[0]), int(parts[1]), int(parts[2]))}",
                               "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _occurred_iso(text: str) -> str | None:
    t = norm(text)
    if RE_EXPIRY.search(t):
        return None
    m = RE_DATETIME.search(t)
    if not m:
        return None
    day = m.group(1).replace("/", "-")
    hm = (m.group(2) or "00:00").split(":")
    try:
        dt = datetime.strptime(f"{day} {int(hm[0]):02d}:{int(hm[1]):02d}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%d %H:%M")


class _BusyOwner(SystemExit):
    """主人在用电脑、采集主动让位（busy_owner）。

    继承 SystemExit 是为了「未被专门处理时」表现和以前一致（打印提示后退出），
    但 ensure_fresh_capture 会先捕获它，做「等一会重试一次 → 降级 unknown」。
    """


BUSY_OWNER_RETRY_SEC = 10


def load_capture(fresh_only: bool = True, allow_busy: bool = False) -> dict:
    if not CAPTURE.exists():
        raise SystemExit(f"capture not found: {CAPTURE}（先跑 scripts/autoclaw_credits_ui_capture2.py）")
    data = json.loads(CAPTURE.read_text(encoding="utf-8"))
    status = data.get("status")
    if status == "busy_owner":
        if allow_busy:
            # 2026-12-21：没采到 ≠ 签到失败。降级成 unknown，别再判 pending。
            return {"status": "unknown", "reason": "busy_owner",
                    "captured_at": data.get("captured_at"), "frames": []}
        raise _BusyOwner(f"capture status='busy_owner', not usable")
    if status != "ok":
        raise SystemExit(f"capture status={status!r}, not usable")
    if fresh_only:
        day_key = datetime.strptime(data["captured_at"][:10], "%Y-%m-%d").date()
        if day_key != date.today():
            raise SystemExit(f"capture is stale ({day_key}), 当天采集才允许登记（防旧值覆盖真余额）")
    return data


def ensure_fresh_capture(run_capture: bool) -> dict:
    try:
        return load_capture(fresh_only=True)
    except _BusyOwner:
        # 2026-12-21：主人在操作时采集会让位，等 10s 再试一次；
        # 仍然是 busy_owner 就返回 unknown（不当成失败/待办）。
        time.sleep(BUSY_OWNER_RETRY_SEC)
        try:
            return load_capture(fresh_only=True)
        except _BusyOwner:
            return load_capture(fresh_only=True, allow_busy=True)
    except SystemExit:
        if not run_capture:
            raise
    env = dict(__import__("os").environ)
    env.setdefault("LOCALAPPDATA", r"C:\Users\Hunter\AppData\Local")
    env["PYTHONIOENCODING"] = "utf-8"
    rc = subprocess.call([sys.executable, str(CAPTURE_SCRIPT)], env=env,
                         cwd=str(ROOT), shell=False)
    if rc != 0:
        raise SystemExit(f"capture script failed rc={rc}")
    return load_capture(fresh_only=True)


def parse_balance(frames: list[dict]) -> int | None:
    for fr in frames:
        lines = fr["lines"]
        # 2026-12-12：AutoClaw2 的标题是「总剩余积分」，旧版才是「总积分」。
        anchor = next((ln for ln in lines
                       if "总积分" in ln["text"] or "总剩余积分" in ln["text"]), None)
        if not anchor:
            continue
        # 新版数字在标题上方（1,200 @ y480，标题 @ y515），旧版在下方；
        # 允许上下各 150px，取**离标题最近**的一个数字。
        # 2026-12-23：原来按 y 升序取第一个——左侧栏图标处的 OCR 噪声「0」
        # （@83,589 与 @516,509，同样是纯数字）会排在真余额「2，200」
        # (@743,550 227x82) 前面，余额被解析成 0，FIFO 把全部条目判成已用光。
        # 余额是这张卡片上字号最大的那个数字，所以改为「面积最大优先，同面积取
        # 离标题最近的」。
        cands = []
        for ln in lines:
            if not (anchor["y"] - 150 < ln["y"] < anchor["y"] + 170):
                continue
            if ln["x"] >= anchor["x"] + 400:
                continue
            m = RE_AMOUNT.match(ln["text"].strip())
            if not m:
                continue
            v = _to_int(m.group(1))
            if v is None:
                continue
            cands.append((-((ln.get("w") or 0) * (ln.get("h") or 0)),
                          abs(ln["y"] - anchor["y"]), v))
        if cands:
            cands.sort()
            return cands[0][2]
    return None


def parse_entries(frames: list[dict]) -> tuple[list[dict], list[str]]:
    entries: dict[tuple, dict] = {}
    warnings: list[str] = []
    for fr in frames:
        lines = sorted(fr["lines"], key=lambda ln: (ln["y"], ln["x"]))
        for e in lines:
            # 2026-12-12 AutoClaw2 明细行格式：「已使用N．到期时间YYYY/MM/DD HH:MM:SS」，
            # 右侧另有「剩余M」。发放额 = 已使用 + 剩余；有效期实测 7 天，用到期时间倒推发放日。
            norm = e["text"].replace("／", "/").replace("：", ":").replace("．", ".")
            # 2026-12-23：OCR 会把「已使用 0」中间的空白认成一个杂字（「已使用》0」，
            # 两帧都出现）→ 原来的 \s* 匹配不上，整条 12-21 / 12-23 第二笔被跳过。
            # 允许「已使用」与数字之间至多 3 个非数字杂字。
            mmeta = re.search(
                r'已使用\D{0,3}?([0-9,，]+).*?到期时间\s*(\d{4}/\d{2}/\d{2})\s*(\d{1,2}:\d{2}(?::\d{2})?)?',
                norm)
            if mmeta:
                used = _to_int(mmeta.group(1))
                if used is None:
                    continue
                try:
                    exp_dt = datetime.strptime(mmeta.group(2), "%Y/%m/%d")
                    if mmeta.group(3):
                        hh, mm, ss = (mmeta.group(3).split(":") + ["0"])[:3]
                        exp_dt = exp_dt.replace(hour=int(hh), minute=int(mm), second=int(ss))
                except ValueError:
                    continue
                occ_dt = exp_dt - timedelta(days=7)
                exp_iso = exp_dt.strftime("%Y-%m-%d %H:%M:%S")
                occ_iso = occ_dt.strftime("%Y-%m-%d %H:%M:%S")
                rem = None
                best_rdy = None
                for rline in lines:
                    if rline is e or rline["x"] < e["x"] + 400:
                        continue
                    if abs(rline["y"] - e["y"]) > 60:
                        continue
                    # 2026-12-23：OCR 把「剩余300」认成「剩宇300」（最后一行的
                    # 300 包已实测，两个帧都一样）→ 原来只认「剩余」就整条丢掉。
                    mr = re.search(r'剩[余宇]\s*([0-9,，]+)', rline["text"])
                    if not mr:
                        continue
                    v = _to_int(mr.group(1))
                    if v is None:
                        continue
                    rdy = abs(rline["y"] - e["y"])
                    if best_rdy is None or rdy < best_rdy:
                        best_rdy, rem = rdy, v
                amount = used + (rem or 0)
                if amount <= 0:
                    continue
                desc = ""
                desc_hit = ""
                best_dy = None
                best_hit_dy = None
                for dline in lines:
                    if dline is e or dline["y"] >= e["y"] - 6:
                        continue
                    if dline["x"] > e["x"] + 400:
                        continue
                    if e["y"] - dline["y"] > 80:
                        continue
                    t = dline["text"].strip()
                    if (not t or t in UI_WORDS or t.startswith("剩余")
                            or RE_DATETIME.search(t) or RE_AMOUNT.match(t)):
                        continue
                    dy = e["y"] - dline["y"]
                    if "签到" in t:
                        if best_hit_dy is None or dy < best_hit_dy:
                            best_hit_dy, desc_hit = dy, t
                        continue
                    if best_dy is None or dy < best_dy:
                        best_dy, desc = dy, t
                if desc_hit:
                    desc = desc_hit
                key = (occ_iso, exp_iso, amount)
                if key not in entries:
                    entries[key] = {"occurred_at": occ_iso, "expires_at": exp_iso,
                                    "amount": amount, "description": desc, "frames": [fr["tag"]]}
                else:
                    old = entries[key]
                    old["frames"].append(fr["tag"])
                    if len(desc) > len(old["description"]) and desc not in UI_WORDS:
                        old["description"] = desc
                continue
            exp_iso = _expiry_iso(e["text"])
            if not exp_iso:
                continue
            ex, ey = e["x"], e["y"]
            # occurred：同一行左侧的日期时间
            occ = None
            best_dx = None
            for o in lines:
                if o is e or o["x"] >= ex:
                    continue
                if abs(o["y"] - ey) > 26:
                    continue
                occ_iso = _occurred_iso(o["text"])
                if not occ_iso:
                    continue
                dx = ex - o["x"]
                if best_dx is None or dx < best_dx:
                    best_dx, occ = dx, occ_iso
            if occ is None:
                warnings.append(f"{fr['tag']}: no occurred for expiry {exp_iso}")
                continue
            # amount：右上的 +N（视觉上比 meta 行高 ~20px）
            amt = None
            best_dy = None
            for a in lines:
                if a is e or a["x"] < ex + 400:
                    continue
                if not (-50 < a["y"] - ey < 30):
                    continue
                m = RE_AMOUNT.match(a["text"].strip())
                if not m:
                    continue
                v = _to_int(m.group(1))
                if v is None:
                    continue
                dy = abs(a["y"] - ey)
                if best_dy is None or dy < best_dy:
                    best_dy, amt = dy, v
            if amt is None:
                warnings.append(f"{fr['tag']}: no amount for expiry {exp_iso}")
                continue
            # description：meta 行上方最近的非日期行
            desc = ""
            best_dy = None
            for dline in lines:
                if dline is e or dline["y"] >= ey - 6:
                    continue
                if ey - dline["y"] > 80:
                    continue
                t = dline["text"].strip()
                if not t or t in UI_WORDS or RE_DATETIME.search(t) or RE_AMOUNT.match(t):
                    continue
                dy = ey - dline["y"]
                if best_dy is None or dy < best_dy:
                    best_dy, desc = dy, t
            key = (occ, exp_iso, amt)
            cand = {"occurred_at": occ, "expires_at": exp_iso,
                    "amount": amt, "description": desc, "frames": [fr["tag"]]}
            if key not in entries:
                entries[key] = cand
            else:
                old = entries[key]
                old["frames"].append(fr["tag"])
                if len(desc) > len(old["description"]) and desc not in UI_WORDS:
                    old["description"] = desc
    out = sorted(entries.values(), key=lambda x: x["occurred_at"], reverse=True)
    return out, warnings


def fifo_remaining(entries: list[dict], balance: int) -> list[dict]:
    """entries 按 occurred 倒序（新→旧）；从旧到新清零直到 consumed 用完。"""
    asc = sorted(entries, key=lambda x: x["occurred_at"])
    total = sum(e["amount"] for e in asc)
    consumed = max(0, total - balance)
    leftovers: dict[int, int] = {}
    for idx, e in enumerate(asc):
        take = min(e["amount"], consumed)
        leftovers[id(e)] = e["amount"] - take
        consumed -= take
    return leftovers


def build_payload(data: dict, balance_override: int | None = None,
                  *, today: date | None = None) -> dict:
    if data.get("status") == "unknown":
        # 2026-12-21：busy_owner 降级路径。显式给 unknown，上层别当成「签到失败/pending」。
        return {"account": ACCOUNT, "status": "unknown", "unknown": True,
                "reason": data.get("reason") or "unknown",
                "captured_at": data.get("captured_at"),
                "total": None, "balance_at_capture": None, "grants": []}
    frames = data.get("frames", [])
    entries, warnings = parse_entries(frames)
    balance = balance_override if balance_override is not None else parse_balance(frames)
    if balance is None:
        raise SystemExit("balance (总积分) not found in capture")
    leftovers = fifo_remaining(entries, balance)
    ref = today or date.today()
    grants = []
    for e in sorted(entries, key=lambda x: x["occurred_at"]):
        rem = leftovers[id(e)]
        expired = bool(e["expires_at"] and e["expires_at"][:10] < ref.isoformat())
        if expired:
            rem = 0
        grants.append({
            "remain": int(rem),
            "expires": e["expires_at"][:10] if e["expires_at"] else None,
            "granted_at": e["occurred_at"][:10],
            "description": e["description"],
            "expires_full": e["expires_at"],
            "amount": e["amount"],
        })
    active_total = sum(g["remain"] for g in grants)
    return {
        "account": ACCOUNT,
        "total": int(active_total),
        "grants": grants,
        "granularity": "per_pack",
        "source": "ui_ocr",
        "fifo_assumed": True,
        "balance_at_capture": int(balance),
        "captured_at": data.get("captured_at"),
        "queried_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "entries_seen": len(entries),
        "warnings": warnings,
        "grants_raw": [
            {"occurred_at": e["occurred_at"], "expires_at": e["expires_at"],
             "amount": e["amount"], "description": e["description"]}
            for e in sorted(entries, key=lambda x: x["occurred_at"])
        ],
    }


def format_text(payload: dict) -> str:
    lines = [f"AutoClaw 积分明细（UI 采集 {payload['captured_at']}，口径=逐条 FIFO 估算）",
             f"总剩余: {payload['total']}（采集时余额 {payload['balance_at_capture']}）",
             f"{'发放':<17}{'到期':<21}{'发放额':>6}{'剩余':>6}  说明"]
    for x in payload["grants_raw"]:
        rem = next((it["remain"] for it in payload["grants"]
                    if it.get("expires_full") == x["expires_at"]), "?")
        mark = "已过期" if (x["expires_at"] or "")[:10] < payload["queried_at"][:10] else ""
        lines.append(f"{x['occurred_at']:<17}{x['expires_at'] or '-':<21}{x['amount']:>6}{rem:>6}  {x['description']} {mark}")
    if payload["warnings"]:
        lines.append("warnings:")
        lines.extend("  " + w for w in payload["warnings"][:10])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="AutoClaw 积分明细（UI 采集解析，只读）")
    ap.add_argument("--json", action="store_true", help="全量 JSON")
    ap.add_argument("--line", action="store_true", help="一行 JSON（status_command 约定）")
    ap.add_argument("--ledger", action="store_true", help="对账 JSON（credits_command）")
    ap.add_argument("--capture", action="store_true",
                    help="无当天新鲜采集时先跑 UI 采集脚本（需 GUI，手动用）")
    ap.add_argument("--allow-stale", action="store_true", help="允许旧采集（仅查看，不登记）")
    ap.add_argument("--balance", type=int, default=None, help="覆盖余额（调试用）")
    args = ap.parse_args(argv)

    if args.allow_stale:
        data = load_capture(fresh_only=False)
    else:
        data = ensure_fresh_capture(args.capture)
    payload = build_payload(data, balance_override=args.balance)

    if args.ledger:
        slim = {k: v for k, v in payload.items() if k not in {"grants_raw"}}
        print(json.dumps(slim, ensure_ascii=False))
        return 0
    if args.line:
        print(json.dumps({"account": ACCOUNT, "balance": payload["total"],
                          "balance_exact": payload["total"],
                          "balance_at_capture": payload["balance_at_capture"],
                          "captured_at": payload["captured_at"]}, ensure_ascii=False))
        return 0
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    g = [x for x in payload["grants"] if x["remain"] > 0] or payload["grants"][-8:]
    print(format_text(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
