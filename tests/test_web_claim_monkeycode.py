# -*- coding: utf-8 -*-
"""web_claim_monkeycode.parse_points 回归测试（2026-12-21）。

背景：MonkeyCode 余额到四位数后页面显示 `2,977`/`3,077`，旧正则 `(\\d+)`
只吃到逗号前一位，把「签到 +100」读成 +1，台账少记 99 分。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from web_claim_monkeycode import parse_points  # noqa: E402


def test_parse_points_comma_grouped() -> None:
    assert parse_points("Yina\n基础会员\n2,977") == 2977
    assert parse_points("Yina\n基础会员 3,077") == 3077


def test_parse_points_plain_number() -> None:
    assert parse_points("Yina 基础会员 277") == 277
    assert parse_points("基础会员0") == 0


def test_parse_points_missing() -> None:
    assert parse_points("登录 / 注册") is None
    assert parse_points("基础会员") is None


def test_claim_delta_is_full_amount() -> None:
    """签到前后各读一次，差值必须是整笔 100，而不是 1。"""
    before = parse_points("Yina\n基础会员\n2,977")
    after = parse_points("Yina\n基础会员\n3,077")
    assert before is not None and after is not None
    assert after - before == 100
