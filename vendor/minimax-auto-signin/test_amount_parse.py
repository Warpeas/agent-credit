"""回归测试：服务端金额是 "400.00" 这类小数字符串时不得崩溃（2026-12-20 修复）。

2026-12-20 实况：/minimax-cloud/api/v1/credit/details 的 granted_amount 从整数变成
字符串 "400.00"，`_today_and_latest_grants()` 里 `int("400.00")` 直接抛
ValueError，verify_claim 整条链路崩掉；账没丢（重试按 already 入账），但每天崩一次。

离线跑：把 signin.call 打桩喂真实服务端返回形状的 details[]，断言解析结果。

跑法：python vendor/minimax-auto-signin/test_amount_parse.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
import time
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("mm_signin", HERE / "signin.py")
signin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(signin)


def now_ms() -> int:
    return int(time.time() * 1000)


def details_body(rows: list[dict]) -> str:
    return json.dumps(
        {"data": {"details": rows, "total_count": len(rows)}},
        ensure_ascii=False,
    )


def grant(granted, remaining, credit_type: int = 2) -> dict:
    return {
        "credit_type": credit_type,
        "granted_amount": granted,
        "remaining_amount": remaining,
        "consumed_amount": 0,
        "granted_at_ms": now_ms(),
        "expire_at_ms": now_ms() + 30 * 24 * 3600 * 1000,
    }


def status_body(points) -> str:
    return json.dumps(
        {"data": {"days": [{"day_no": 2, "points": points, "bonus_points": 0,
                            "status": signin.DAY_CLAIMED, "is_today": True}]},
         "base_resp": {"status_code": 0, "status_msg": "ok"}},
        ensure_ascii=False,
    )


def check(name: str, got, expected) -> int:
    ok = got == expected
    print(f"[{'ok' if ok else 'FAIL'}] {name}: got={got!r} expected={expected!r}")
    return 0 if ok else 1


def main() -> int:
    failures = 0

    # 1) 崩点本身：明细里的金额是 "400.00"
    signin.call = lambda _path: (200, details_body([grant("400.00", "400.00")]))
    grants, _latest = signin._today_and_latest_grants()
    failures += check("_today_and_latest_grants 解析 \"400.00\"",
                      [(g["granted"], g["remain"]) for g in (grants or [])], [(400, 400)])

    # 2) verify_claim 全链路：回执 400 vs 明细 "400.00" → verified，不抛异常
    verdict, info = signin.verify_claim(400)
    failures += check("verify_claim 判 verified", verdict, "verified")
    failures += check("verify_claim detail_amount", info.get("detail_amount"), 400)

    # 3) 浮点 / 整数 / 空值 / None 兜底
    for raw, expected in [("400.00", 400), (400.0, 400), (400, 400),
                          ("", 0), (None, 0), ("abc", 0)]:
        failures += check(f"_amount_int({raw!r})", signin._amount_int(raw), expected)

    # 4) 已签分支（status 的 points 也是字符串）照样报实发额
    signin.call = lambda _path: (200, status_body("400.00"))
    failures += check("today_granted 解析 \"400.00\"", signin.today_granted(), 400)

    print("全部通过" if not failures else f"{failures} 项失败")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
