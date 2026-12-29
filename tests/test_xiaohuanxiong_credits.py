# -*- coding: utf-8 -*-
"""商汤小浣熊积分明细解析回归（agent_credit/xiaohuanxiong_credits.py）。

样本严格按 2026-12-11 起 ui_claim_xiaohuanxiong.ps1 已实测通过的 UIA 控件名排版：
一条到账 = 「每日积分发放」+「YYYY-MM-DD 00:00 · 有效期至 MM-DD 24:00」+「+300」。
这里钉住三件事：

1. 三行组能解析出 granted_at / amount / expires_at（含跨年：12-29 → 次年 01-04）。
2. 认不出的行只记 unparsed + 原因，**绝不**猜类型、绝不拿余额倒推；spend 恒为空。
3. 载荷 sync_ready=false 时 checkin.sync 拒绝写台账；catalog 侧 sync_enabled=false
   的账户在默认对账轮被跳过（只有显式 --only 才跑）。

用法：
    python tests/test_xiaohuanxiong_credits.py     # 不依赖 pytest
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_credit import checkin  # noqa: E402
from agent_credit import ledger  # noqa: E402
from agent_credit import xiaohuanxiong_credits as xhx  # noqa: E402

# 明细面板展开后的控件名（含两条到账、积分构成/明细标题、规则原话、余额、返回）
NAMES_OK = [
    "最小化", "最大化", "关闭", "返回",
    "积分构成", "积分明细",
    "每日积分发放", "2026-12-29 00:00 · 有效期至 01-04 24:00", "+300",
    "每日积分发放", "2026-12-28 00:00 · 有效期至 01-03 24:00", "+300",
    "每日积分每天 00:00 发放，默认当日 24:00 清零，当天登录后有效期延长至 7 天",
    "可用积分: 9,188",
]


def test_parse_valid_triples() -> None:
    parsed = xhx.parse_names(NAMES_OK)
    assert parsed["balance"] == 9188, parsed["balance"]
    assert len(parsed["earn"]) == 2, parsed["earn"]
    first = parsed["earn"][0]
    assert first["granted_at"] == "2026-12-29"
    assert first["amount"] == 300
    # 跨年：12-29 发放、有效期至 01-04 → 次年 01-04
    assert first["expires_at"] == "2027-01-04", first["expires_at"]
    assert parsed["earn"][1]["expires_at"] == "2027-01-03"
    assert parsed["spend"] == []
    assert parsed["reasons"] == [], parsed["reasons"]


def test_duplicate_windows_deduped() -> None:
    """主窗口与独立明细窗口会各报一次同名控件：按发放日+金额+到期日去重。"""
    parsed = xhx.parse_names(NAMES_OK + NAMES_OK)
    assert len(parsed["earn"]) == 2, [e["granted_at"] for e in parsed["earn"]]


def test_broken_entry_goes_unparsed() -> None:
    names = [
        "积分构成", "积分明细",
        # 金额行被消耗排版顶掉（未验证的方向）：不能猜成到账
        "每日积分发放", "2026-12-27 00:00 · 有效期至 01-01 24:00", "-120",
        "可用积分: 2,000",
    ]
    parsed = xhx.parse_names(names)
    assert parsed["earn"] == [], parsed["earn"]
    assert parsed["unparsed"], "破损条目必须留痕"
    assert any("+金额" in u["reason"] or "未识别" in u["reason"] for u in parsed["unparsed"])
    assert parsed["reasons"], "没有到账时必须给原因"


def test_panel_not_open_returns_empty_with_reason() -> None:
    parsed = xhx.parse_names(["可用积分: 300", "登录"])
    assert parsed["earn"] == [] and parsed["spend"] == []
    assert any("没匹配到任何" in r for r in parsed["reasons"]), parsed["reasons"]


def test_spend_never_guessed() -> None:
    """消耗排版未验证：spend 恒为空，并且载荷带说明。"""
    parsed = xhx.parse_names(NAMES_OK + ["消耗 120 积分", "剩余 300"])
    assert parsed["spend"] == []
    assert "未验证" in parsed["spend_note"]
    assert any("消耗" in "".join(u["raw"]) or "未识别" in u["reason"] for u in parsed["unparsed"])


def test_payload_is_not_sync_ready() -> None:
    capture = {"status": "ok", "captured_at": "2026-12-29 23:30:00",
               "panel_open": True, "names": NAMES_OK}
    payload = xhx.build_payload(capture)
    assert payload["sync_ready"] is False
    assert payload["balance"] == 9188
    assert len(payload["earn"]) == 2
    # 人读输出不能因为空字段炸掉
    assert "sync_ready=false" in xhx.format_text(payload) or "未接" in xhx.format_text(payload)


def test_sync_refuses_uncalibrated_payload() -> None:
    """sync_ready=false 的载荷必须被 checkin 拒绝，且台账一分不动。"""
    data = ledger.empty_ledger()
    ledger.grant(data, "xiaohuanxiong", 300, "daily", date(2026, 12, 28))
    before = ledger.remaining(data, "xiaohuanxiong", date(2026, 12, 29))
    capture = {"status": "ok", "captured_at": "2026-12-29 23:30:00",
               "panel_open": True, "names": NAMES_OK}
    payload = xhx.build_payload(capture)
    try:
        checkin._apply_sync_payload({"id": "xiaohuanxiong"}, payload, data, date(2026, 12, 29))
    except ValueError as exc:
        assert "sync_ready" in str(exc), str(exc)
    else:
        raise AssertionError("sync_ready=false 的载荷不应被写入台账")
    assert ledger.remaining(data, "xiaohuanxiong", date(2026, 12, 29)) == before


def test_sync_enabled_false_skips_default_round() -> None:
    acc = {"credits_command": "python scripts/xiaohuanxiong_credits.py --ledger",
           "sync_enabled": False}
    assert checkin._sync_command(acc, explicit=False) == ""
    assert checkin._sync_command(acc, explicit=True).endswith("--ledger")
    # 没标这个字段的账户行为不变
    assert checkin._sync_command({"credits_command": "x"}, explicit=False) == "x"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok {name}")
    print("all passed")
