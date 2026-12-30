# -*- coding: utf-8 -*-
"""checkin 对外部脚本 stdout 标记的解析回归（2026-12-22）。

MiniMax 12-22 实况：先 [unconfirmed] 再 UI 兜底成功（[granted] + [ok] 签到成功），
旧逻辑见 [unconfirmed] 就判 pending，把已到账的成功又记成未确认。
"""
from __future__ import annotations

from agent_credit.checkin import _manual_line, _unconfirmed_final

UNCONFIRMED_THEN_FAIL = """\
[claim] HTTP 200
[receipt] claimed=1000
[unconfirmed] 回执成功但服务端发放明细未出现今日条目（回执 +1000，最近一笔发放日 2026-12-21）；改走 UI 兜底
[ui_fallback] notfound：MiniMax Code 没有可见窗口（未启动/最小化到托盘)
"""

UNCONFIRMED_THEN_UI_OK = """\
[claim] HTTP 200
[receipt] claimed=1000
[unconfirmed] 回执成功但服务端发放明细未出现今日条目（回执 +1000，最近一笔发放日 2026-12-21）；改走 UI 兜底
[ui_fallback] claimed：按钮点击后消失，用时 1s；renderers=0
[granted] 1000
[ok] 签到成功（UI 兜底）
"""


def test_unconfirmed_stays_when_ui_failed() -> None:
    out = _unconfirmed_final(UNCONFIRMED_THEN_FAIL)
    assert out and "最近一笔发放日 2026-12-21" in out


def test_unconfirmed_cleared_when_ui_fallback_succeeded() -> None:
    assert _unconfirmed_final(UNCONFIRMED_THEN_UI_OK) == ""


def test_no_marker_is_empty() -> None:
    assert _unconfirmed_final("[already] 今日已签到\n[granted] 1000\n") == ""


MANUAL_SLIDER = """\
[15:31] #click: sendinput 已点击「领取积分」
[15:33] MANUAL: 网页端弹出滑块安全验证，请人工拖动完成后重试；本脚本不模拟/不绕过验证
"""


def test_manual_marker_keeps_manual() -> None:
    """2026-12-30 实况：卡在滑块 = 需要人工，不能被客户端兜底的 failed 盖掉。"""
    detail = _manual_line(MANUAL_SLIDER)
    assert detail.startswith("网页端弹出滑块安全验证")
    assert "MANUAL:" not in detail


def test_manual_marker_absent() -> None:
    assert _manual_line("[already] 今日已领取\n[granted] 300\n") == ""