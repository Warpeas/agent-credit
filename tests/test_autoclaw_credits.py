# -*- coding: utf-8 -*-
"""AutoClaw 积分明细解析回归（agent_credit/autoclaw_credits.py）。

样本是 2026-12-23 09:48 真实采集的 OCR 帧（1660x1510 窗口，logs/autoclaw_credits）。
当天踩到三个 OCR 噪声坑，都靠猜会反复踩，所以用真实帧钉住：

1. 左侧栏图标处认出两个纯数字「0」（@83,589 / @516,509）。旧 parse_balance 按 y 升序
   取第一个 → 余额被解析成 0，FIFO 把全部发放判成已用光（total 0，7 笔全剩 0）。
2. 「已使用 0」中间被认成杂字：「已使用》0」→ 旧正则 \\s* 匹配不上，整条丢掉。
3. 「剩余 300」被认成「剩宇 300」→ 旧正则只认「剩余」，整条丢掉。

期望：balance=2200、7 条发放（含 12-23 两笔 500/300）、FIFO 后不减不撞。

用法：
    python tests/test_autoclaw_credits.py     # 不依赖 pytest
"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent_credit import autoclaw_credits as ac  # noqa: E402

# g1_credits 帧（页面刚打开，含「总剩余积分」标题）+ 噪声「0」
FRAME_BALANCE = {"tag": "g1_credits", "lines": [
    {"y": 589, "w": 26, "h": 36, "text": "0", "x": 83},
    {"y": 509, "w": 12, "h": 20, "text": "0", "x": 516},
    {"y": 596, "w": 52, "h": 25, "text": "限免", "x": 488},
    {"y": 550, "w": 227, "h": 82, "text": "2，200", "x": 743},
    {"y": 585, "w": 206, "h": 32, "text": "总剩余积分O", "x": 996},
    {"y": 722, "w": 165, "h": 31, "text": "奖励积分O", "x": 741},
    {"y": 786, "w": 130, "h": 49, "text": "2，200", "x": 742},
]}

# g3_r01 帧（明细翻到最后一页，含三种 OCR 噪声）
FRAME_ENTRIES = {"tag": "g3_r01", "lines": [
    {"y": 226, "w": 207, "h": 33, "text": "每日签到奖励", "x": 731},
    {"y": 288, "w": 560, "h": 31, "text": "已使用0．到期时间2026／12／2611：41：54", "x": 733},
    {"y": 396, "w": 207, "h": 33, "text": "每日签到奖励", "x": 731},
    {"y": 458, "w": 559, "h": 31, "text": "已使用0．到期时间2026／12／2700：巧：35", "x": 733},
    {"y": 566, "w": 207, "h": 33, "text": "每日签到奖励", "x": 731},
    {"y": 618, "w": 560, "h": 45, "text": "已使用》0．到期时间2026／12／2800：02：54", "x": 733},
    {"y": 736, "w": 207, "h": 33, "text": "每日签到奖励", "x": 731},
    {"y": 798, "w": 559, "h": 31, "text": "已使用0．到期时间2026／12／2917：56：59", "x": 733},
    {"y": 906, "w": 207, "h": 33, "text": "每日签到奖励", "x": 731},
    {"y": 968, "w": 560, "h": 31, "text": "已使用0．到期时间2026／12／3000：09：48", "x": 733},
    {"y": 1077, "w": 207, "h": 33, "text": "每日签到奖励", "x": 731},
    {"y": 1139, "w": 560, "h": 31, "text": "已使用》0．到期时间2026／12／3000：09：48", "x": 733},
    {"y": 1305, "w": 146, "h": 28, "text": "没有更多了", "x": 1039},
    {"y": 256, "w": 130, "h": 30, "text": "剩余300", "x": 1365},
    {"y": 426, "w": 130, "h": 30, "text": "剩余300", "x": 1365},
    {"y": 596, "w": 130, "h": 30, "text": "剩余300", "x": 1365},
    {"y": 766, "w": 130, "h": 30, "text": "剩余300", "x": 1365},
    {"y": 936, "w": 130, "h": 30, "text": "剩余500", "x": 1365},
    {"y": 1107, "w": 130, "h": 30, "text": "剩宇300", "x": 1365},
]}


# g1c_detail 帧里滚出去上界的那条（12-17，每日签到 200）
FRAME_EARLY = {"tag": "g1c_detail", "lines": [
    {"y": 735, "w": 207, "h": 33, "text": "每日签到", "x": 731},
    {"y": 765, "w": 130, "h": 30, "text": "剩余200", "x": 1365},
    {"y": 797, "w": 560, "h": 31, "text": "已使用0．到期时间2026／12／2400：04：24", "x": 733},
]}


def test_parse_balance_ignores_noise_zero() -> None:
    # 噪声「0」在 509/589 两个高度，真余额 2，200 在 550，标题在 585。
    assert ac.parse_balance([FRAME_BALANCE]) == 2200


def test_parse_entries_tolerates_ocr_noise() -> None:
    entries, warnings = ac.parse_entries([FRAME_ENTRIES])
    assert warnings == []
    assert len(entries) == 6  # 6 行（12-23 两笔都在）
    got = sorted((e["occurred_at"][:10], e["amount"]) for e in entries)
    assert got == [
        ("2026-12-19", 300),
        ("2026-12-20", 300),
        ("2026-12-21", 300),   # 「已使用》0」那条
        ("2026-12-22", 300),
        ("2026-12-23", 300),   # 「剩宇300」那条
        ("2026-12-23", 500),
    ]
    # 两帧合起来（真实采集）：多出上界的 12-17 200，共 7 条
    both, _ = ac.parse_entries([FRAME_EARLY, FRAME_ENTRIES])
    assert len(both) == 7
    assert sum(e["amount"] for e in both) == 2200


def test_balance_equals_fifo_total() -> None:
    data = {"status": "ok", "captured_at": "2026-12-23 09:48:15",
            "frames": [FRAME_BALANCE, FRAME_EARLY, FRAME_ENTRIES]}
    # 真实帧的发放/到期日是固定字符串，过期判定要跟「采集当天」比；不注入时钟的话
    # 这条断言会随真实日期漂移（12-26/27/28 一过，那几笔就被按过期清零 → total 1,100）。
    payload = ac.build_payload(data, today=date(2026, 12, 23))
    assert payload["balance_at_capture"] == 2200
    assert payload["total"] == 2200  # 7 笔都没被使用过


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as exc:  # noqa: PERF203
                failed += 1
                print("FAIL", name, exc)
    sys.exit(1 if failed else 0)