"""check_research_answers 的凭据判定自检：真凭据必须 ALERT，方案名/路径/占位符必须 skip。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_research_answers import is_leak, LEAK_PATTERNS  # noqa: E402

CASES = [
    # (文本, 期望是否泄露)
    ("Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9", True),
    ("Authorization: Bearer abcdef1234567890abcdef1234567890", True),
    ("Authorization: Cloud-IDE-JWT <token>", False),
    ("Authorization: 'Cloud-IDE-JWT'", False),
    ("Authorization: Cloud-IDE-JWT", False),
    ("Authorization: Bearer <redacted>", False),
    ("/api/client-activities/daily_check_in/actions/check_in", False),
    ("https://api.trae.cn/trae/api/v2/ug/checkin_credits/claim", False),
    ("eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9eyJhbGciOiJIUzI1NiJ9", True),  # JWT 规则直接命中
    # 2026-12-25：仓库里的文件名/备份名不是凭据（既有误报）
    ("data/_ledger_backup_20261024_before_mmbonus_fix.json", False),
    ("备份 `data/_ledger_backup_20261024_before_mmbonus_f` 里的旧账", False),
    ("logs/checkin_2026-12-24.log", False),
    # 反过来：独立的长串、URL 路径里的长串仍然要报（别把真令牌放过）
    ("A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8S9t0", True),
    ("https://api.trae.cn/api/v1/abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG", True),
]


def judge(text: str) -> bool:
    for label, pat in LEAK_PATTERNS:
        for m in pat.finditer(text):
            before = text[max(0, m.start() - 96):m.start()]
            after = text[m.end():m.end() + 24]
            leak, _ = is_leak(label, m.group(0), before, after)
            if leak:
                return True
    return False


bad = 0
for text, expect in CASES:
    got = judge(text)
    ok = got == expect
    if not ok:
        bad += 1
    print(f"{'ok  ' if ok else 'FAIL'} expect={'ALERT' if expect else 'skip ':<5} got={'ALERT' if got else 'skip ':<5} {text[:58]}")

print("")
print("FAIL count =", bad)
raise SystemExit(1 if bad else 0)
