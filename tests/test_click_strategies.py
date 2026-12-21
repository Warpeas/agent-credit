# -*- coding: utf-8 -*-
"""点击策略与调度器的回归测试（2026-12-21）。

只测「顺序 / 跳过 / 短路 / 记账」这些纯逻辑，不碰 GUI：真实点击由
scripts/visible_click.ps1 负责，策略在这里换成假的。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent_credit.click_strategies import (  # noqa: E402
    ClickDispatcher,
    ClickResult,
    ClickTarget,
    Strategy,
)


class FakeStrategy(Strategy):
    def __init__(self, name: str, ok: bool, *, ready: bool = True) -> None:
        self.name = name
        self.ok = ok
        self.ready = ready
        self.calls = 0

    def available(self) -> bool:
        return self.ready

    def click(self, target: ClickTarget) -> tuple[bool, str]:
        self.calls += 1
        return self.ok, f"{self.name} 结果"


def test_stops_at_first_success() -> None:
    first = FakeStrategy("sendinput", False)
    second = FakeStrategy("mouse_event", True)
    third = FakeStrategy("uia-invoke", True)
    result = ClickDispatcher([first, second, third]).click(ClickTarget(name="领取"))
    assert isinstance(result, ClickResult)
    assert result.ok and result.method == "mouse_event"
    assert [a.method for a in result.attempts] == ["sendinput", "mouse_event"]
    assert third.calls == 0


def test_skips_unavailable_and_unknown() -> None:
    cdp = FakeStrategy("cdp", True, ready=False)
    send = FakeStrategy("sendinput", True)
    result = ClickDispatcher([send, cdp], order=("cdp", "nope", "sendinput")).click(
        ClickTarget(name="领取"))
    assert result.ok and result.method == "sendinput"
    assert [a.method for a in result.attempts] == ["cdp", "nope", "sendinput"]
    assert "不可用" in result.attempts[0].detail
    assert "没有注册" in result.attempts[1].detail
    assert cdp.calls == 0


def test_all_fail_reports_last_reason() -> None:
    result = ClickDispatcher(
        [FakeStrategy("sendinput", False), FakeStrategy("mouse_event", False)]
    ).click(ClickTarget(name="领取"))
    assert not result.ok and result.method == ""
    assert result.detail == "mouse_event 结果"
    assert len(result.attempts) == 2


def test_summary_is_log_friendly() -> None:
    result = ClickDispatcher(
        [FakeStrategy("sendinput", False), FakeStrategy("mouse_event", True)]
    ).click(ClickTarget(name="领取"))
    assert result.summary() == "mouse_event: sendinput=fail, mouse_event=ok"


def test_target_without_locator_skips_visible_strategies() -> None:
    """没有控件名/窗口标识时不能去点「随便哪个窗口」。"""
    target = ClickTarget(name="", process="", title="")
    assert target.visible_ready() is False
    assert ClickTarget(name="领取", title="小浣熊").visible_ready() is True
    assert ClickTarget(name="领取", process="Xiaohuanxiong").visible_ready() is True
