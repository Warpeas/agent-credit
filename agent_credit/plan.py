"""签到计划（checkin-plan.yaml）：决定「今天签谁」。

为什么单独一份文件：catalog.yaml 记录的是「怎么签」（claim_policy / claim_mode /
脚本 / 路径 / 额度口径），是长期事实；checkin-plan.yaml 记录的是「今天/这段时间
签谁」，会经常临时改（停用、时间窗、顺序、超时/重试）。checkin 与
_daily_chain.ps1 每次启动都现读，改一行即生效，不需要改代码。

语义（与 checkin-plan.yaml 顶部注释一致）：
  * 文件里没有列出的账户**默认启用**，沿用 catalog 的 claim 策略；
  * disabled_from/disabled_to（含首尾）或 enabled: false → 今日停用：不启动
    客户端、不点击、不做对账/明细采集（避免任何路径顺带拉起客户端）；
  * window: "HH:MM-HH:MM" 每日允许执行的时间窗，窗口外同样不启动客户端；
  * order: 同轮执行顺序（小的先跑），未写的按 catalog 顺序排在其后；
  * timeout / retry: 覆盖 catalog 的 command_timeout / 本轮外部命令重试次数。
"""
from __future__ import annotations

import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .catalog import accounts
from .paths import ROOT
from .yaml_lite import load_yaml

PLAN_PATH = Path(os.environ.get("AGENT_CREDIT_PLAN", ROOT / "checkin-plan.yaml"))


def _entries() -> list[dict[str, Any]]:
    """计划里的账户条目；文件缺失/解析失败时返回空列表（= 全部默认启用）。"""
    if not PLAN_PATH.exists():
        return []
    try:
        data = load_yaml(PLAN_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict):
        return []
    raw = data.get("accounts") or []
    return [e for e in raw if isinstance(e, dict) and e.get("id")]


def entry(account_id: str) -> dict[str, Any] | None:
    needle = str(account_id).strip().lower()
    for e in _entries():
        if str(e.get("id") or "").strip().lower() == needle:
            return e
    return None


def _date(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return date.fromisoformat(value.strip()[:10])
    except ValueError:
        return None


def _window_ok(window: Any, now: datetime) -> bool:
    """window: "HH:MM-HH:MM"（含首尾，可跨零点如 23:00-02:00）。格式不对视为不限。"""
    if not isinstance(window, str) or "-" not in window:
        return True
    try:
        start_s, end_s = [p.strip() for p in window.split("-", 1)]
        sh, sm = [int(p) for p in start_s.split(":")]
        eh, em = [int(p) for p in end_s.split(":")]
    except ValueError:
        return True
    cur = now.hour * 60 + now.minute
    start = sh * 60 + sm
    end = eh * 60 + em
    if start <= end:
        return start <= cur <= end
    return cur >= start or cur <= end


def blocked_reason(account_id: str, on: date | None = None,
                   now: datetime | None = None) -> str | None:
    """今天不能签的原因；None = 按计划启用。

    返回串直接进 checkin 的 detail / 看板，所以自带「今日停用」前缀，
    主人一眼能看出这不是故障、也不是待办。
    """
    e = entry(account_id)
    if not e:
        return None
    on = on or date.today()
    now = now or datetime.now()
    reason = str(e.get("reason") or "").strip()
    if e.get("enabled") is False:
        return "今日停用：checkin-plan.yaml enabled: false" + (f"（{reason}）" if reason else "")
    start = _date(e.get("disabled_from"))
    end = _date(e.get("disabled_to"))
    if (start or end) and (start is None or start <= on) and (end is None or on <= end):
        span = f"{start or '...'}~{end or '...'}"
        return f"今日停用：checkin-plan.yaml 停用 {span}" + (f"（{reason}）" if reason else "")
    if not _window_ok(e.get("window"), now):
        return f"不在时间窗：checkin-plan.yaml {e.get('window')}"
    return None


def overrides(account_id: str) -> dict[str, Any]:
    """计划里可覆盖的运行参数（timeout / retry），只取合法值。"""
    e = entry(account_id) or {}
    out: dict[str, Any] = {}
    for key in ("timeout", "retry"):
        value = e.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            out[key] = value
    return out


def sort_key(acc: dict[str, Any]) -> tuple[int, int]:
    """执行顺序：显式 order 小的先跑；未写的排在其后，保持 catalog 顺序。"""
    index = {a["id"]: i for i, a in enumerate(accounts())}
    e = entry(acc["id"]) or {}
    order = e.get("order")
    if isinstance(order, int) and not isinstance(order, bool):
        return (0, order)
    return (1, index.get(acc["id"], 999))


def _state(blocked: str | None) -> str:
    if blocked is None:
        return "enabled"
    if blocked.startswith("不在时间窗"):
        return "window"
    return "disabled"


def snapshot(on: date | None = None, now: datetime | None = None) -> dict[str, Any]:
    """今天谁会签、谁停用、为什么——`credit.py checkin --list` 与看板同源。"""
    on = on or date.today()
    now = now or datetime.now()
    planned = {str(e.get("id")).strip().lower(): e for e in _entries()}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for acc in sorted(accounts(), key=sort_key):
        seen.add(acc["id"])
        blocked = blocked_reason(acc["id"], on, now)
        e = planned.get(acc["id"]) or {}
        rows.append({
            "id": acc["id"],
            "name": acc["name"],
            "state": _state(blocked),
            "detail": blocked or "",
            "order": e.get("order"),
            "window": e.get("window"),
            "claim_mode": acc.get("claim_mode"),
            "claim_policy": acc.get("claim_policy"),
        })
    # 计划里写了、catalog 里还没有的 id 也报出来：拼错 id 时能当场看见。
    for aid, e in planned.items():
        if aid in seen:
            continue
        blocked = blocked_reason(aid, on, now)
        rows.append({
            "id": aid,
            "name": str(e.get("name") or aid),
            "state": _state(blocked),
            "detail": blocked or "",
            "order": e.get("order"),
            "window": e.get("window"),
            "claim_mode": None,
            "claim_policy": None,
        })
    return {
        "date": on.isoformat(),
        "now": now.strftime("%Y-%m-%d %H:%M:%S"),
        "plan_file": str(PLAN_PATH),
        "plan_exists": PLAN_PATH.exists(),
        "accounts": rows,
    }
