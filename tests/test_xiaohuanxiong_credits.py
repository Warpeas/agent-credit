# -*- coding: utf-8 -*-
"""商汤小浣熊积分明细解析与落账回归（agent_credit/xiaohuanxiong_credits.py）。

样本取自 2026-12-29 23:4x 真实采集的控件名（logs/xiaohuanxiong_credits_capture.json），
排版是「标题行 / 时间行 / 金额行」三行一组，加上「可用积分」与「积分构成」四桶：

  每日积分领取   2026-12-29 00:06 · 有效期 7 天      +300
  每日积分到期清零  2026-12-28 23:59 · 12-22 发放    −104
  任务消耗 · 空调选购调研 · 6 次对话 2026-12-21 22:46 −1309

钉住四件事：
1. 到账/清零/任务消耗三类都能逐笔认出来，旧版「有效期至 MM-DD 24:00」文案也兼容；
2. 明细不给逐笔余额——不造这个字段，只用「构成桶之和 == 可用积分」做交叉校验；
3. 落账后 entries 合计 == 页面可用积分，到账与消耗/清零在 credit_events 分栏；
4. 对不上就整笔拒绝（宁可少写，不写错），重复跑不重复记事件。

用法：
    python tests/test_xiaohuanxiong_credits.py     # 不依赖 pytest
"""
from __future__ import annotations

import copy
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_credit import checkin  # noqa: E402
from agent_credit import ledger  # noqa: E402
from agent_credit import xiaohuanxiong_credits as xhx  # noqa: E402

TODAY = date(2026, 12, 29)

# 真实采集片段（顺序与页面一致：积分构成 → 明细 → 余额）
NAMES_REAL = [
    "积分构成", "每日额度", "分笔到期，到期日见明细", "2100", "积分",
    "每月额度", "0", "积分",
    "奖励积分", "各笔到期日见明细", "7879", "积分",
    "加油包", "0", "积分",
    "积分明细", "每日积分需当天领取，领取后到账，有效期为 7 天。",
    "每日积分领取", "2026-12-29 00:06 · 有效期 7 天", "+300",
    "每日积分到期清零", "2026-12-28 23:59 · 12-22 发放", "−104",
    "每日积分领取", "2026-12-28 00:05 · 有效期 7 天", "+300",
    "每日积分领取", "2026-12-27 11:05 · 有效期 7 天", "+300",
    "每日积分领取", "2026-12-26 10:58 · 有效期 7 天", "+300",
    "每日积分领取", "2026-12-25 00:09 · 有效期 7 天", "+300",
    "每日积分领取", "2026-12-24 18:20 · 有效期 7 天", "+300",
    "每日积分发放", "2026-12-23 00:09 · 有效期 7 天", "+300",
    "每日积分发放", "2026-12-22 16:46 · 有效期 7 天", "+300",
    "每日积分发放", "2026-12-21 10:29 · 有效期 7 天", "+300",
    "任务消耗 · 更新角色推荐配装信息 · 4 次对话 2026-12-22 19:32 −196",
    "任务消耗 · 空调选购调研 · 6 次对话 2026-12-21 22:46 −1309",
    "我的账号", "可用积分", "9979",
]


def _payload(names=None):
    return xhx.build_payload({"status": "ok", "captured_at": "2026-12-29 23:50:00",
                              "panel_open": True, "names": names or NAMES_REAL})


def test_parse_real_detail() -> None:
    parsed = xhx.parse_names(NAMES_REAL)
    assert parsed["balance"] == 9979, parsed["balance"]
    assert parsed["composition"] == {"daily": 2100, "monthly": 0, "bonus": 7879, "pack": 0}
    dates = [e["granted_at"] for e in parsed["earn"]]
    # 12-21 ~ 12-29 每天一笔，共 9 笔
    assert dates == ["2026-12-29", "2026-12-28", "2026-12-27", "2026-12-26",
                     "2026-12-25", "2026-12-24", "2026-12-23", "2026-12-22",
                     "2026-12-21"], dates
    # 「有效期 7 天」含领取当天：12-29 → 01-04（跨年）
    assert parsed["earn"][0]["expires_at"] == "2027-01-04", parsed["earn"][0]
    assert parsed["earn"][-1]["type"] == "每日积分发放"
    assert parsed["reasons"] == [], parsed["reasons"]


def test_parse_spend_kinds() -> None:
    parsed = xhx.parse_names(NAMES_REAL)
    by_type: dict[str, list[dict]] = {}
    for s in parsed["spend"]:
        by_type.setdefault(s["type"], []).append(s)
    assert by_type["每日积分到期清零"][0]["amount"] == -104
    assert by_type["每日积分到期清零"][0]["batch"] == "12-22 发放"
    tasks = by_type["任务消耗"]
    assert [(t["occurred_at"], t["amount"], t["title"]) for t in tasks] == [
        ("2026-12-22", -196, "更新角色推荐配装信息"),
        ("2026-12-21", -1309, "空调选购调研"),
    ], tasks
    # 逐笔余额：明细里没有，必须不造字段
    assert all("balance" not in s for s in parsed["spend"] + parsed["earn"])


def test_old_wording_still_parses() -> None:
    """2026-12-11 版客户端/网页写「有效期至 MM-DD 24:00」+ 单控件余额。"""
    names = ["积分明细",
             "每日积分发放", "2026-12-29 00:00 · 有效期至 01-04 24:00", "+300",
             "可用积分: 9,188"]
    parsed = xhx.parse_names(names)
    assert parsed["balance"] == 9188
    assert parsed["earn"][0]["expires_at"] == "2027-01-04"


def test_duplicate_windows_deduped() -> None:
    parsed = xhx.parse_names(NAMES_REAL + NAMES_REAL)
    assert len(parsed["earn"]) == 9, len(parsed["earn"])
    assert len(parsed["spend"]) == 3, parsed["spend"]


def test_broken_entry_unparsed() -> None:
    names = ["每日积分领取", "2026-12-29 00:06 · 有效期 7 天", "−300"]
    parsed = xhx.parse_names(names)
    assert parsed["earn"] == []
    assert parsed["unparsed"], "认不出的条目必须留痕"
    assert parsed["reasons"], "没有到账时必须给原因"


def test_apply_writes_split_events() -> None:
    data = ledger.empty_ledger()
    payload = _payload()
    assert payload["sync_ready"] is True
    result = xhx.apply_payload(data, payload, TODAY)
    # entries 合计 == 页面可用积分（逐笔 7 天窗口内的批次 + 奖励积分桶）
    assert result["after"] == 9979, result
    st = ledger.state(data, "xiaohuanxiong")
    sources = {e["source"] for e in st["entries"]}
    assert sources == {"奖励积分", "每日积分领取", "每日积分发放"}, sources
    # 12-22 那笔已过期（12-28 23:59 清零），不再进活条目
    assert not any(e["granted_at"] == "2026-12-22" for e in st["entries"])
    events = st["credit_events"]
    kinds = {k: [e for e in events if e["kind"] == k] for k in ("earn", "spend", "expire")}
    assert len(kinds["earn"]) == 9 and len(kinds["spend"]) == 2 and len(kinds["expire"]) == 1
    assert sum(e["amount"] for e in kinds["earn"]) == 2700
    assert sorted(e["amount"] for e in kinds["spend"]) == sorted([-196, -1309])


def test_apply_is_idempotent() -> None:
    data = ledger.empty_ledger()
    payload = _payload()
    xhx.apply_payload(data, payload, TODAY)
    first = list(ledger.state(data, "xiaohuanxiong")["credit_events"])
    xhx.apply_payload(data, copy.deepcopy(payload), TODAY)
    assert ledger.state(data, "xiaohuanxiong")["credit_events"] == first


def test_apply_refuses_composition_mismatch() -> None:
    data = ledger.empty_ledger()
    payload = copy.deepcopy(_payload())
    # 每日额度桶比可见活批次还小 → 明细自相矛盾，必须拒绝
    payload["composition"]["daily"] = 2400
    try:
        xhx.apply_payload(data, payload, TODAY)
    except ValueError as exc:
        assert "矛盾" in str(exc) or "对不上" in str(exc), str(exc)
    else:
        raise AssertionError("构成对不上时不应落账")
    assert ledger.state(data, "xiaohuanxiong")["entries"] == []


def test_apply_refuses_without_balance() -> None:
    data = ledger.empty_ledger()
    payload = copy.deepcopy(_payload())
    payload["balance"] = None
    try:
        xhx.apply_payload(data, payload, TODAY)
    except ValueError as exc:
        assert "可用积分" in str(exc), str(exc)
    else:
        raise AssertionError("没有余额时不应落账")


def test_sync_dispatch_ui_detail() -> None:
    """credits_command 输出 {"ui_detail": {...}} 时，checkin.sync 走明细落账通道。"""
    data = ledger.empty_ledger()
    result = checkin._apply_sync_payload({"id": "xiaohuanxiong"},
                                         {"ui_detail": _payload()}, data, TODAY)
    assert result["mode"] == "ui-detail"
    assert result["after"] == 9979


def test_sync_refuses_uncalibrated_payload() -> None:
    data = ledger.empty_ledger()
    try:
        checkin._apply_sync_payload({"id": "xiaohuanxiong"},
                                    {"sync_ready": False, "balance": 1}, data, TODAY)
    except ValueError as exc:
        assert "sync_ready" in str(exc), str(exc)
    else:
        raise AssertionError("sync_ready=false 的载荷不应被写入台账")


def test_sync_enabled_false_skips_default_round() -> None:
    """保留的闸门：将来若要临时停掉某账户的默认对账轮。"""
    acc = {"credits_command": "python scripts/xiaohuanxiong_credits.py --ledger",
           "sync_enabled": False}
    assert checkin._sync_command(acc, explicit=False) == ""
    assert checkin._sync_command(acc, explicit=True).endswith("--ledger")
    assert checkin._sync_command({"credits_command": "x"}, explicit=False) == "x"


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as exc:
                failed += 1
                print("FAIL", name, exc)
    sys.exit(1 if failed else 0)
