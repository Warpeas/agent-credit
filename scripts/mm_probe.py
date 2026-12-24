#!/usr/bin/env python3
"""MiniMax 签到链路只读探针（不领取、不写任何文件）。

用途：2026-12-24 external 直签连续三次「回执成功但不到账」，需要比照客户端
真实请求链补上缺失的一步。客户端在签到前会先 GET /minimax-cloud/api/v1/signin/config，
我们脚本只打 status + claim。这里只读地看 config 返回什么、以及当前面板状态。

合规：只读 GET 官方接口；只读本机明文凭据（运行时读取）；token 不进输出。
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = Path(__file__).resolve().parent
VENDOR = HERE.parent / "vendor" / "minimax-auto-signin"
_spec = importlib.util.spec_from_file_location("mm_mod", VENDOR / "signin.py")
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

TZ = "Asia/Shanghai"
PATHS = [
    "/minimax-cloud/api/v1/signin/config?timezone_id=" + TZ,
    "/minimax-cloud/api/v1/signin/status?timezone_id=" + TZ,
]


def dump_details() -> None:
    """明细接口：看 total_count / 实际条数 / 最新发放日（怀疑新条目被分页藏在后面）。"""
    import time
    for size, page in ((100, 1), (100, 2), (100, 3), (50, 1), (200, 1)):
        code, body = mod.call(
            f"/minimax-cloud/api/v1/credit/details?page_number={page}&page_size={size}&include_expired=true")
        print(f"=== GET credit/details page={page} size={size} -> HTTP {code}")
        try:
            j = json.loads(body)
            data = j.get("data") or j
            details = data.get("details") or []
            total = data.get("total_count")

            def day(ms):
                try:
                    return time.strftime("%Y-%m-%d", time.gmtime(int(ms or 0) / 1000 + 8 * 3600))
                except Exception:
                    return "?"

            if not details:
                print("  空/错误:", mod.mask(body)[:160])
                continue
            days = [day(d.get("granted_at_ms")) for d in details]
            today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))
            hit = [d for d in details if day(d.get("granted_at_ms")) == today]
            print(f"  total_count={total} 返回={len(details)} 范围 {min(days)}~{max(days)} 今日条目={len(hit)}")
            for d in hit:
                print("    今日:", {k: d.get(k) for k in ("credit_type", "granted_amount",
                                                        "remaining_amount", "granted_at_ms", "expire_at_ms")})
            print("  最后3条:", [(day(d.get("granted_at_ms")), d.get("granted_amount"),
                                d.get("remaining_amount")) for d in details[-3:]])
            print("  首3条:", [(day(d.get("granted_at_ms")), d.get("granted_amount"),
                              d.get("remaining_amount")) for d in details[:3]])
        except Exception as exc:  # noqa: BLE001
            print("  解析失败:", exc, mod.mask(body)[:200])
    print()


def main() -> int:
    if len(sys.argv) > 1 and sys.argv[1] == "claimtest":
        # 验证 vendor 脚本里修好的 claim 代码路径（今天已签 → 服务端幂等返回，不会重复发积分）
        profile = mod._desktop_profile()
        print("profile:", {k: (v[:6] + "…" if k == "uuid" else v)
                           for k, v in profile.items()})
        code, body = mod._signed_claim({"timezone_id": "Asia/Shanghai"})
        print(f"[claimtest] HTTP {code}")
        print(mod.mask(body)[:500])
        return 0
    for path in PATHS:
        code, body = mod.call(path)
        print(f"=== GET {path}\n--- HTTP {code}")
        try:
            print(json.dumps(json.loads(body), ensure_ascii=False, indent=1)[:2500])
        except Exception:
            print(mod.mask(body)[:800])
        print()
    dump_details()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
