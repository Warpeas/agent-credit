# -*- coding: utf-8 -*-
"""每日巡检档案（分级日志）：logs/daily/YYYY-MM-DD/ 下按四级分开放。

为什么要有它：以往一天的线索散在 logs/ 根目录——checkin_YYYY-MM-DD.log、
checkin_last.json、ledger.json、board/board-YYYY-MM-DD.md、chain_state.json……
事后排查要满目录捞，还容易把不同日期的中间快照混在一起。现在每天一个文件夹，
由粗到细四级，翻一层就知道当天到底发生了什么：

    logs/daily/2026-12-22/
      1-签到结果/
        result.json   本轮最终结果快照（每账户 status / detail / 实发金额）
        result.md     人读：按「成功 / 待处理 / 跳过」分组的一页汇总
      2-台账/
        ledger.json       台账快照（每次 ledger 落盘自动刷新）
        ledger-delta.json 当天入账条目 + 各账户当日余额（从快照算）
        board.md          当日积分看板副本
      3-运行流程/
        flow.jsonl   步骤流水：一行一事件（run_start / account_result / sync / board…）
        flow.md      同上的时间线人读版
        chain.log    _daily_chain.ps1 的阶段心跳（等空闲 / 续跑 / ac2 / 看板…）
      4-日志/
        checkin.log  当日 checkin 原始日志全文（logs/checkin_YYYY-MM-DD.log 的副本）

写档案只是排查副产物：任何一步失败都被吞掉并记一行提示，绝不影响签到结果本身。
旧路径（logs/checkin_*.log、logs/checkin_last.json 等）继续照写，脚本/计划任务不用改。
"""
from __future__ import annotations

import json
import shutil
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .paths import LOG_DIR

DAILY_ROOT = LOG_DIR / "daily"
RESULT_DIR = "1-签到结果"
LEDGER_DIR = "2-台账"
FLOW_DIR = "3-运行流程"
RAW_DIR = "4-日志"
_DIRS = (RESULT_DIR, LEDGER_DIR, FLOW_DIR, RAW_DIR)

_STATUS_LABELS = {
    "ok": "成功",
    "pending": "待处理 / 未确认",
    "manual": "待处理 / 需人工",
    "failed": "失败",
    "login_expired": "登录态失效",
    "skipped": "跳过",
}


def _iso(on: date | str | None = None) -> str:
    if on is None:
        return date.today().isoformat()
    if isinstance(on, date):
        return on.isoformat()
    return str(on)[:10]


def _safe(fn, *args, **kwargs) -> Any:
    """档案是副产物：写失败绝不能把签到带挂。"""
    try:
        return fn(*args, **kwargs)
    except Exception:  # noqa: BLE001 - 与签到主流程隔离
        return None


def day_dir(on: date | str | None = None) -> Path:
    """当天档案目录（顺手把四级子目录建好）。"""
    root = DAILY_ROOT / _iso(on)
    for sub in _DIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)
    return root


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# 3-运行流程：步骤流水
# ---------------------------------------------------------------------------

def flow(event: str, on: date | str | None = None, **fields: Any) -> None:
    """追加一行流程事件到 3-运行流程/flow.jsonl，并刷新 flow.md 时间线。"""
    def _do() -> None:
        d = day_dir(on)
        rec = {"ts": _now(), "event": event}
        rec.update(fields)
        path = d / FLOW_DIR / "flow.jsonl"
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        _render_flow_md(d)

    _safe(_do)


def _render_flow_md(day: Path) -> None:
    """把 flow.jsonl 渲染成一页时间线（人读）。"""
    src = day / FLOW_DIR / "flow.jsonl"
    if not src.exists():
        return
    lines = [f"# 运行流程 · {day.name}", ""]
    try:
        raw = src.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for ln in raw:
        try:
            rec = json.loads(ln)
        except (ValueError, TypeError):
            continue
        ts = str(rec.get("ts") or "")[11:]
        ev = str(rec.get("event") or "")
        rest = ", ".join(
            f"{k}={_short(v)}" for k, v in rec.items() if k not in ("ts", "event"))
        lines.append(f"- `{ts}` **{ev}**" + (f"：{rest}" if rest else ""))
    (day / FLOW_DIR / "flow.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _short(value: Any, limit: int = 160) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ---------------------------------------------------------------------------
# 1-签到结果
# ---------------------------------------------------------------------------

def write_result(on: date | str | None = None, results: list[Any] | None = None,
                 only: str | None = None, at: str | None = None) -> None:
    """落 1-签到结果/result.json + result.md，并把每个账户结果写进流程流水。"""
    if results is None:
        return

    def _do() -> None:
        d = day_dir(on)
        accounts: dict[str, dict[str, Any]] = {}
        ordered: list[dict[str, Any]] = []
        for r in results:
            item = {
                "id": r.account_id,
                "name": r.name,
                "status": r.status,
                "amount": int(r.amount or 0),
                "detail": r.detail,
                "deferred": bool(getattr(r, "deferred", False)),
                "sync_deferred": bool(getattr(r, "sync_deferred", False)),
            }
            accounts[r.account_id] = item
            ordered.append(item)
            flow("account_result", on=on, id=r.account_id, name=r.name,
                 status=r.status, amount=item["amount"],
                 detail=_short(r.detail, 200))
        payload = {
            "date": _iso(on),
            "at": at or _now(),
            "only": only,
            "accounts": accounts,
        }
        # 局部跑（checkin --only xxx，例如每小时 UI 重试）不能把当天全量结果覆盖成
        # 单账户版：单独写 result-part-<id>.json/.md，全量 result.* 保持不动。
        stem = f"result-part-{only}" if only else "result"
        (d / RESULT_DIR / f"{stem}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        (d / RESULT_DIR / f"{stem}.md").write_text(
            _format_result_md(payload, ordered), encoding="utf-8")

    _safe(_do)


def _format_result_md(payload: dict[str, Any], ordered: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for it in ordered:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    summary = " / ".join(
        f"{k} {counts[k]}" for k in
        ("ok", "pending", "manual", "failed", "login_expired", "skipped") if k in counts)

    lines = [f"# 签到结果 · {payload['date']}", "",
             f"生成于 {payload['at']}" + (f"（仅 {payload['only']}）" if payload.get("only") else ""),
             f"汇总：{summary}", ""]

    groups = [
        (("ok",), "成功"),
        (("pending", "manual", "failed", "login_expired"), "待处理"),
        (("skipped",), "跳过"),
    ]
    for keys, title in groups:
        rows = [it for it in ordered if it["status"] in keys]
        if not rows:
            continue
        lines += [f"## {title}", "",
                  "| 账户 | 结果 | 实发 | 详情 |",
                  "|---|---|---:|---|"]
        for it in rows:
            detail = str(it.get("detail") or "").replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {it.get('name') or it['id']} | {_STATUS_LABELS.get(it['status'], it['status'])} | "
                f"{it.get('amount') or ''} | {detail[:400]} |")
        lines.append("")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# 2-台账
# ---------------------------------------------------------------------------

def keep_ledger(data: dict[str, Any], on: date | str | None = None) -> None:
    """台账每次落盘时刷新 2-台账/ledger.json 快照 + 当日变动摘要。"""
    def _do() -> None:
        from . import ledger

        iso = _iso(on)
        d = day_dir(on)
        (d / LEDGER_DIR / "ledger.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        day = date.fromisoformat(iso)
        entries_today: list[dict[str, Any]] = []
        remaining: dict[str, int] = {}
        for acc_id, st in (data.get("accounts") or {}).items():
            remaining[acc_id] = int(ledger.remaining(data, acc_id, day))
            for e in st.get("entries") or []:
                if str(e.get("granted_at") or "")[:10] == iso:
                    entries_today.append({
                        "account": acc_id,
                        "id": e.get("id"),
                        "amount": e.get("amount"),
                        "remaining": e.get("remaining"),
                        "source": e.get("source"),
                        "expires_at": e.get("expires_at"),
                    })
        delta = {
            "date": iso,
            "generated_at": _now(),
            "entries_today": entries_today,
            "remaining": remaining,
            "total_remaining": sum(remaining.values()),
        }
        (d / LEDGER_DIR / "ledger-delta.json").write_text(
            json.dumps(delta, ensure_ascii=False, indent=2), encoding="utf-8")

    _safe(_do)


def keep_board(on: date | str | None = None, md_path: Path | str | None = None) -> None:
    """把当日看板 Markdown 复制进 2-台账/board.md。"""
    def _do() -> None:
        iso = _iso(on)
        src = Path(md_path) if md_path else LOG_DIR / "board" / f"board-{iso}.md"
        if not src.is_file():
            return
        dst = day_dir(iso) / LEDGER_DIR / "board.md"
        if src.resolve() != dst.resolve():
            shutil.copyfile(src, dst)

    _safe(_do)


# ---------------------------------------------------------------------------
# 4-日志
# ---------------------------------------------------------------------------

def archive_log(on: date | str | None = None) -> None:
    """把当日 checkin 原始日志复制进 4-日志/checkin.log。"""
    def _do() -> None:
        iso = _iso(on)
        src = LOG_DIR / f"checkin_{iso}.log"
        if not src.is_file():
            return
        dst = day_dir(iso) / RAW_DIR / "checkin.log"
        if src.resolve() != dst.resolve():
            shutil.copyfile(src, dst)

    _safe(_do)


def finish_checkin(on: date | str | None = None) -> None:
    """一轮 checkin 结束时的收尾：归档原始日志并写流程结束事件。"""
    archive_log(on)
    flow("checkin_end", on=on)


# ---------------------------------------------------------------------------
# 说明文件（logs/daily/README.md）
# ---------------------------------------------------------------------------

README = """# 每日巡检档案（logs/daily/<日期>/）

每天一个文件夹，按由粗到细四级分开放，排查时逐层往下翻：

| 目录 | 放什么 | 例子 |
|---|---|---|
| `1-签到结果/` | 当天每账户的签到结论 | `result.md`（一页汇总：成功/待处理/跳过）、`result.json`（机器读） |
| `2-台账/` | 当天积分账本与对账结果 | `ledger.json` 快照、`ledger-delta.json` 当日入账、`board.md` 看板副本 |
| `3-运行流程/` | 按时间顺序的步骤流水 | `flow.md` / `flow.jsonl`（per-account 结果、对账、看板）、`chain.log`（链路阶段心跳） |
| `4-日志/` | 原始全量日志 | `checkin.log`（= logs/checkin_YYYY-MM-DD.log 的当日副本） |

以上由 agent_credit/journal.py 在 checkin / 对账 / 看板落盘时自动写入；
旧路径（logs/checkin_last.json、logs/chain_state.json、logs/board/ 等）照旧保留。
"""


def ensure_readme() -> None:
    def _do() -> None:
        DAILY_ROOT.mkdir(parents=True, exist_ok=True)
        path = DAILY_ROOT / "README.md"
        if not path.exists():
            path.write_text(README, encoding="utf-8")

    _safe(_do)


# 让 import 即准备好根目录（无副作用之外的东西；失败吞掉）
ensure_readme()