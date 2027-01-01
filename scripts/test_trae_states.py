"""Trae 签到卡片三态判据回归测试。

背景
----
2026-10-09 Trae 与 TraeCode 合并为 TRAE，客户端 UI 改版后**账户条不再显示积分
余额**，「读余额看点击前后差额」这条主判据连续两天静默失效——不报错，只是悄悄退回
「今日已签」文案兜底，于是入账额度再也跟不上服务端调额（免费日额度 2026-09-30 就
从 150 改成了 100）。失效持续两天才被发现，就是因为没有任何东西在守着它。

所以这里把判据正则**从 ps1 源码里抠出来**跑一遍真实样本，防止以后改了正则而样本
没跟上。正则只存在于 scripts/ui_claim_trae.ps1，这里不复制副本。

样本来自 2026-10-13 的实测 OCR dump（logs/ocr_dump_trae.txt），保留 OCR 的识别
错误（「头亻象」「氵去」），因为判据必须容忍这种抖动。

用法：
    python scripts/test_trae_states.py
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PS1 = ROOT / "scripts" / "ui_claim_trae.ps1"

# ps1 里集中定义的判据正则（改了那边的名字，这里会直接报错而不是悄悄放过）
PATTERN_VARS = (
    "RE_GRANTED", "RE_GRANTED2", "RE_OFFER", "RE_ALREADY", "RE_SIGNBTN",
    "RE_CARD_OFFER", "RE_CARD_CLAIMED",  # 2026-12-09 新版「每日签到」卡片
    "RE_CARD_FREE",  # 2026-12-23 免费用户档「免费用户签到得50积分」
    "RE_IDE_FORM", "RE_AGENT_BTN", "RE_TRUST_MODAL", "RE_TRUST_BTN",  # 2027-01-01 形态切换
)

# 2027-01-01：形态识别 + IDE→Agent 切换按钮样本，来自当日真实 OCR dump
# （logs/ocr_dump_trae.txt 的 09:53:35 trae-topbar-1 与 12-31 00:00:55 trae-home）。
FORM_SAMPLES = [
    (
        "IDE-新界面",
        2520, 1460,
        [
            ("IDE", 114, 41, 43, 21), ("资源管理器", 141, 133, 162, 33),
            ("agent-credit", 351, 39, 165, 30), ("Agent/", 2000, 41, 114, 28),
            ("TRAE", 1560, 146, 76, 24), ("Build With TRAE", 1200, 500, 300, 40),
        ],
        "ide", ("Agent/", 2057, 55),
    ),
    (
        "Agent-首页",
        3600, 2040,
        [
            ("TRAE", 32, 65, 90, 24), ("新建任务", 30, 110, 130, 30),
            ("Yina", 72, 1970, 60, 24), ("免费", 130, 1970, 50, 24),
            ("730", 3100, 65, 40, 24),
        ],
        "agent", None,
    ),
    (
        "欢迎页",
        2400, 1400,
        [("打开文件夹", 400, 500, 180, 30), ("新建项目", 400, 560, 180, 30)],
        "welcome", None,
    ),
    (
        "更新页",
        2400, 1400,
        [("文件（F）", 20, 10, 80, 20), ("新版本就绪，重启打开", 800, 600, 300, 30)],
        "update", None,
    ),
]

TRUST_SAMPLES = [
    (["是否信任这些文件夹？", "信任文件夹", "暂不信任"], "信任文件夹"),
    (["是否信任这些文件夹？", "暂不信任"], "暂不信任"),
    (["每日签到", "免费用户签到得50积分"], None),
]

# 卡片三态。lines 是 OCR 文本行；granted/offer/already 是 ps1 三个函数的期望返回值。
SAMPLES = {
    "刚领取": {
        "lines": [
            "．今日签到，",
            "已获得100积分。下次可在头亻象菜单中签到。",
            "今日已签(3s)",
        ],
        "granted": 100,
        "offer": 0,
        "already": False,
    },
    "未签": {
        "lines": [
            "每日领100积分",
            "升级会员，每日多领100积分",
            "签到",
            "升级权益",
            "0用户71294228173免费",
        ],
        "granted": 0,
        "offer": 100,
        "already": False,
    },
    "已签稳定": {
        "lines": [
            "夺会员首月立减¥30",
            "升级会员立即获得大额积分，专享模型优惠，",
            "高峰期优先响应。",
            "立即升级",
        ],
        "granted": 0,
        "offer": 0,
        "already": True,
    },
    # 2026-12-23：卡片文案改成「免费用户签到得50积分，会员用户签到额外得100积分」，
    # 免费用户实发 50（客户端签到快照 credits=50）。样本取自当日白天实测 OCR。
    "新卡片-免费档": {
        "lines": [
            "每日签到",
            "免费用户签到得50积分，会员用户签到额外得100积分",
            "升级权益",
            "签到",
            "Yina免费",
        ],
        "granted": 0,
        "offer": 50,
        "already": False,
    },
    # 2026-12-09 新卡片：左侧菜单「每日签到」→ 弹出卡片「〖每日签到〕领取 100 积分」。
    # 样本来自当日实测 OCR dump，保留「〖〕」括号识别抖动。
    "新卡片-未签": {
        "lines": [
            "〖每日签到〕领取积分",        # OCR 漏掉数字（与实测一致）
            "〖每日签到〕领取 100 积分",   # 偶尔带数字
            "开通会员每日可领200积分",
            "升级权益",
            "Yina免费",
        ],
        "granted": 0,
        "offer": 100,
        "already": False,
    },
    "新卡片-已领": {
        "lines": [
            "〖每日签到〕领取 100 积分",
            "升级权益",
            "已领取",                      # 点击黑钮后按钮变成「已领取」
            "Yina免费",
        ],
        "granted": 0,
        "offer": 100,
        "already": False,
        "claimed": True,                   # 新卡片路线专属到账判据
    },
}

# Find-SignButton 用同一份未签 dump 的坐标：(text, x, y, w, h)
# entry 是入口行「每日领100积分」@94,1514；干扰项包含左侧栏历史任务名与「升级权益」。
SIGNBTN_ENTRY_Y = 1514
SIGNBTN_WIN_W = 2880
SIGNBTN_LINES = [
    ("配置Trae每日自动签到", 40, 863, 274, 28),
    ("查询签到入口与积分规则", 40, 999, 307, 28),
    ("每日领100积分", 94, 1514, 179, 26),
    ("升级会员，每日多领100积分", 50, 1562, 310, 24),
    ("签到", 145, 1622, 51, 25),
    ("升级权益", 377, 1622, 104, 26),
    ("0用户71294228173免费", 44, 1720, 336, 48),
]
SIGNBTN_EXPECT = "签到"

# 2026-12-23：夜间小屏（远程桌面 1024x768，窗口最大化也只有 1040x736）把卡片标题
# 「每日签到」漏字认成「每日到」。样本取自 logs/ocr_dump_trae.txt 的 00:06:26
# trae-dailycard-open 帧（(text, x, y)），入口「每日签到」当时在 @57,348。
NIGHT_WIN_W = 1040
NIGHT_ENTRY_Y = 348
NIGHT_CARD_LINES = [
    ("每日到", 55, 549),
    ("升级", 72, 639),
    ("Yina", 62, 695),
]
BIG_CARD_LINES = [
    ("每日签到", 118, 1153),
    ("免费用户签到得50积分，会员用户签到额外得100积分", 62, 1212),
]
NEG_TITLE_LINES = [
    ("检查今日签到情况", 40, 600),
    ("配置Trae每日自动签到", 40, 700),
    ("每日到", 500, 549),          # 不在左 35% 内
    ("每日到", 55, 900),           # 不在入口行下方 340px 内
]


def load_patterns() -> dict[str, str]:
    src = PS1.read_text(encoding="utf-8-sig")
    out: dict[str, str] = {}
    for name in PATTERN_VARS:
        m = re.search(r"^\$" + name + r"\s*=\s*'(.*)'\s*$", src, re.M)
        if not m:
            sys.exit(f"FAIL: {PS1.name} 里找不到 ${name} —— 正则已改名？测试与脚本漂移了。")
        out[name] = m.group(1)
    return out


def find_granted(lines: list[str], p: dict[str, str]) -> int:
    for t in lines:
        m = re.search(p["RE_GRANTED"], t) or re.search(p["RE_GRANTED2"], t)
        if m:
            return int(m.group(1))
    return 0


def find_offer(lines: list[str], p: dict[str, str]) -> int:
    for t in lines:
        m = (re.search(p["RE_OFFER"], t) or re.search(p["RE_CARD_OFFER"], t)
             or re.search(p["RE_CARD_FREE"], t))
        if m:
            return int(m.group(1))
    return 0


def find_card_claimed(lines: list[str], p: dict[str, str]) -> bool:
    """新卡片路线：点击黑钮后按钮变「已领取」= 到账证据。"""
    return any(re.search(p["RE_CARD_CLAIMED"], t) for t in lines)


def test_already(lines: list[str], p: dict[str, str]) -> bool:
    return any(re.search(p["RE_ALREADY"], t) for t in lines)


def find_sign_button(lines: list[tuple], entry_y: int, win_w: int, p: dict[str, str]):
    """镜像 ps1 的 Find-SignButton：入口行下方、左侧栏内、长度 ≤4 的短文本按钮。"""
    x_max = int(win_w * 0.35)
    best = None
    for text, x, y, w, h in lines:
        if len(text) > 4:
            continue
        if not re.search(p["RE_SIGNBTN"], text):
            continue
        if x >= x_max or y <= entry_y or (y - entry_y) > 260:
            continue
        if best is None or y < best[2]:
            best = (text, x, y, w, h)
    return best


def find_card_title(lines: list[tuple], entry_y: int, win_w: int, p: dict[str, str]):
    """镜像 Invoke-DailyCardClaim 的卡片标题锚：先找完整「每日签到」，再降级短标题。

    降级规则（2026-12-23）：入口行下方 340px 内、左 35% 宽里的「每日签到/每日签/每日到」
    短行（^每[日曰](签到|签|到)$）也认作卡片标题。
    """
    for text, x, y in lines:
        if "每日签到" in text:
            return (text, x, y)
    x_max = int(win_w * 0.35)
    for text, x, y in lines:
        if x >= x_max:
            continue
        if y < entry_y - 40 or y > entry_y + 340:
            continue
        t = re.sub(r"\s+", "", text)
        if re.match(r"^每[日曰](签到|签|到)$", t):
            return (text, x, y)
    return None


def get_trae_form(lines: list[tuple], win_w: int, win_h: int, p: dict[str, str]) -> str:
    """镜像 ps1 的 Get-TraeForm（顺序必须一致）。"""
    for text, x, y, _w, _h in lines:
        if y < int(win_h * 0.80) or x >= int(win_w * 0.35):
            continue
        if re.search(r"Yina|用户\s*\d+|免费|Free", text):
            return "agent"
    joined = " ".join(t[0] for t in lines)
    if re.search(r"每日签到|每日领|立即签到", joined):
        return "agent"
    if re.search(r"打开文件夹|新建项目|最近打开|欢迎使用", joined):
        return "welcome"
    if re.search(r"新版本就绪|重启打开|重启以更新", joined):
        return "update"
    if re.search(r"文件\s*（F）|编辑\s*（E）|" + p["RE_IDE_FORM"], joined):
        return "ide"
    if re.search(r"Build With TRAE|新建任务|TRAE\s*宝", joined):
        return "agent"
    return "unknown"


def find_agent_btn(lines: list[tuple], win_w: int, win_h: int, p: dict[str, str]):
    """镜像 ps1 的 Invoke-IdeToAgentSwitch 按钮定位。"""
    for text, x, y, w, h in lines:
        if x < int(win_w * 0.60) or y > int(win_h * 0.12):
            continue
        if re.search(p["RE_AGENT_BTN"], text):
            return (text, x + int(w / 2), y + int(h / 2))
    return None


def find_trust_btn(lines: list[str], p: dict[str, str]):
    if not any(re.search(p["RE_TRUST_MODAL"], t) for t in lines):
        return None
    for t in lines:
        if re.search(p["RE_TRUST_BTN"], t):
            return t.strip()
    return None


def main() -> int:
    p = load_patterns()
    print(f"正则来源 {PS1.relative_to(ROOT)}")
    for k in PATTERN_VARS:
        print(f"  ${k:<12} = {p[k]!r}")
    print()

    failed = 0
    print(f"{'样本':<14} {'granted':>8} {'offer':>7} {'already':>8} {'claimed':>8}   结果")
    for name, s in SAMPLES.items():
        lines = s["lines"]
        got = (
            find_granted(lines, p),
            find_offer(lines, p),
            test_already(lines, p),
            find_card_claimed(lines, p),
        )
        want = (s["granted"], s["offer"], s["already"], s.get("claimed", False))
        ok = got == want
        failed += 0 if ok else 1
        flag = "ok" if ok else f"FAIL 期望 {want}"
        print(f"{name:<14} {got[0]:>8} {got[1]:>7} {str(got[2]):>8} {str(got[3]):>8}   {flag}")

    btn = find_sign_button(SIGNBTN_LINES, SIGNBTN_ENTRY_Y, SIGNBTN_WIN_W, p)
    got_btn = btn[0] if btn else None
    ok = got_btn == SIGNBTN_EXPECT
    failed += 0 if ok else 1
    print()
    print(f"按钮定位: 命中={got_btn!r} 期望={SIGNBTN_EXPECT!r}  {'ok' if ok else 'FAIL'}")

    # 卡片标题锚（含 2026-12-23 小屏 OCR 降级）
    anchor_cases = [
        ("夜间小屏-漏字", NIGHT_CARD_LINES, NIGHT_ENTRY_Y, NIGHT_WIN_W, ("每日到", 55, 549)),
        ("大窗-完整", BIG_CARD_LINES, 1153, 2280, ("每日签到", 118, 1153)),
        ("负例-长句/越界", NEG_TITLE_LINES, NIGHT_ENTRY_Y, NIGHT_WIN_W, None),
    ]
    print()
    for name, lines, ey, ww, want in anchor_cases:
        got = find_card_title(lines, ey, ww, p)
        ok = got == want
        failed += 0 if ok else 1
        print(f"卡片标题锚 {name:<12} 命中={got!r} 期望={want!r}  {'ok' if ok else 'FAIL'}")

    # 形态识别 + IDE→Agent 切换按钮（2027-01-01）
    print()
    for name, ww, hh, ls, want_form, want_btn in FORM_SAMPLES:
        got_form = get_trae_form(ls, ww, hh, p)
        got_btn = find_agent_btn(ls, ww, hh, p) if got_form == "ide" else None
        ok = got_form == want_form and got_btn == want_btn
        failed += 0 if ok else 1
        print(f"形态识别 {name:<12} 形态={got_form:<8} 按钮={got_btn!r}  {'ok' if ok else f'FAIL 期望 {want_form}/{want_btn}'}")
    for lines, want in TRUST_SAMPLES:
        got = find_trust_btn(lines, p)
        ok = got == want
        failed += 0 if ok else 1
        print(f"信任弹窗 {lines[0]:<18} 命中={got!r} 期望={want!r}  {'ok' if ok else 'FAIL'}")

    print()
    print("FAIL count =", failed)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
