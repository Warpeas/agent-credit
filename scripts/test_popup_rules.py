"""共享弹窗规则回归测试（popup_rules.json）。

判据失效是静默的：弹窗遮罩吞掉点击后，签到脚本只会报 pending/failed。
这里镜像 scripts/common_popup.ps1 的 Find-PopupOverlay 逻辑，跑真实样本，
保证「强标记 + 明确关闭控件」才允许点击，且绝不误关签到控件与窗口系统关闭按钮。

用法：python scripts/test_popup_rules.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = ROOT / "scripts" / "popup_rules.json"
RULES = json.loads(RULES_PATH.read_text(encoding="utf-8"))


def find_marker(lines):
    for ln in lines:
        t = ln["text"]
        if any(re.search(ex, t) for ex in RULES["exclude"]):
            continue
        if any(re.search(mk, t) for mk in RULES["markers"]):
            return ln
    return None


def find_overlay(lines, win_w=0, win_h=0):
    marker = find_marker(lines)
    if not marker:
        return None
    close, best = None, 1 << 30
    my = marker.get("y", -1)
    for ln in lines:
        t = ln["text"].strip()
        if t not in RULES["close_words"]:
            continue
        x, y = ln.get("x", -1), ln.get("y", -1)
        if win_w and win_h and x >= 0 and y >= 0:
            if x > int(win_w * 0.95) and y < int(win_h * 0.05):
                continue
            if t in ("×", "✕"):
                if x < int(win_w * 0.45) or y < int(win_h * 0.03):
                    continue
                if my >= 0 and y > my + 150:
                    continue
        score = abs(y - my) if (my >= 0 and y >= 0) else 0
        if close is None or score < best:
            close, best = (ln, t), score
    if not close:
        return None
    return marker, close[0], close[1]


def line(text, x=-1, y=-1, w=0, h=0):
    return {"text": text, "x": x, "y": y, "w": w, "h": h}


SAMPLES = [
    (
        "小浣熊年度总结弹窗", 3200, 2040,
        [line("我的 2026 × 小浣熊", 1200, 1260, 500, 60),
         line("查看我的年度报告", 1400, 1520, 300, 50),
         line("×", 1953, 491, 40, 40),
         line("领取积分", 420, 1440, 200, 50)],
        ("我的 2026 × 小浣熊", "×"),
    ),
    (
        "Trae 文件夹信任弹窗", 3600, 2040,
        [line("是否信任这些文件夹？", 1200, 700, 700, 40),
         line("信任文件夹", 2200, 1220, 220, 60),
         line("暂不信任", 1950, 1220, 160, 60)],
        ("是否信任这些文件夹？", "信任文件夹"),
    ),
    (
        "LobsterAI 新用户专享", 2090, 1525,
        [line("新用户专享", 700, 300, 200, 40),
         line("立即解锁", 700, 1200, 250, 60),
         line("×", 1442, 418, 40, 40)],
        ("新用户专享", "×"),
    ),
    (
        "负例-签到页无弹窗", 3200, 2040,
        [line("每日签到", 150, 300, 200, 40),
         line("每日签到 领取 50 积分", 500, 900, 400, 40),
         line("领取积分", 420, 1440, 200, 50),
         line("我知道了", 2800, 1800, 120, 40)],
        None,
    ),
    (
        "负例-只认窗口系统关闭按钮", 2520, 1460,
        [line("是否信任这些文件夹？", 1000, 500, 600, 40),
         line("×", 2490, 20, 30, 30)],
        None,
    ),
    (
        "负例-活动弹窗是签到目标", 2400, 1400,
        [line("专属活动权益", 800, 400, 300, 40),
         line("立即查收", 800, 500, 200, 40),
         line("每天领 100 Credits", 800, 600, 300, 40),
         line("我知道了", 1900, 1200, 120, 40)],
        None,
    ),
]


def main() -> int:
    failed = 0
    print(f"规则来源 {RULES_PATH.relative_to(ROOT)}")
    for name, w, h, lines, want in SAMPLES:
        got = find_overlay(lines, w, h)
        got_pair = (got[0]["text"], got[2]) if got else None
        ok = got_pair == want
        failed += 0 if ok else 1
        print(f"{name:<22} 命中={got_pair!r} 期望={want!r}  {'ok' if ok else 'FAIL'}")
    print("\nFAIL count =", failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
