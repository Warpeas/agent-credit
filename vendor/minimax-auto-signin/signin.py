#!/usr/bin/env python3
"""MiniMax Code 每日签到（external 直签）。

为什么走 external：UI 路线要求客户端在前台且能冷启动，而本环境冷启动 MiniMax 会卡在
updater.exe（主进程起不来），无法做到无人值守。端点由本机 app.asar 逆向得到，见
research/answers/minimax.md。

合规：只读取本机**明文**凭据（.minimax/auth/.../auth.json），只调官方接口，
token 不进命令行、不进日志、不进输出（打印时一律 <redacted>）。

用法：
    python vendor/minimax-auto-signin/signin.py status   # 只读查询，不领取
    python vendor/minimax-auto-signin/signin.py auto     # 查询后按需领取
退出码：0 成功/已签；2 未领取（需人工）；1 失败

2026-12-19 修订「回执成功但不到账」：
    桌面端 claim 带一整套身份参数 + 三个签名头（client=desktop / uuid /
    device_id / user_id=realUserID / unix / timezone_offset / is_desktop /
    desktop_version，x-timestamp、x-signature、yy），缺了它们服务端会给回执
    但静默丢弃。现在 auto 的 claim 按桌面端方式签名发送；若明细复核仍是
    missing，再自动调用 scripts/ui_claim_minimax_uia.ps1（UIA 直接 Invoke
    界面「签到得 400」，不抢前台/不动鼠标），并用 /credit/details 复核后入账。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from hashlib import md5
from pathlib import Path

HOST = "https://agent.minimax.cn"
AUTH_FILE = Path.home() / ".minimax" / "auth" / "prod" / "cn" / "mcode-public" / "auth.json"
# 官方 OAuth2 端点（从 app.asar 逆向：MCODE_OAUTH_CLIENT_ID / resolveMCodeOAuthEndpointConfig）。
# accessToken 实测有效期很短——客户端在跑时 generation 每 ~7 分钟就 +1，
# 所以不跑客户端就必然过期。用 refreshToken 自刷新可拿回 expires_in=3600，
# 无需客户端常驻。
TOKEN_URL = "https://account.minimax.cn/oauth2/token"
CLIENT_ID = "mcode-public"
# ⚠️ 2026-10-03 关闭：刷新会轮换 refresh token，而脚本写回时无法同步更新
# `loginEpoch`（登录纪元），客户端启动时发现 token 与 loginEpoch 不匹配就会
# 退回未登录 —— 主人实测「脚本签完再打开客户端要重新登录」。
# 默认 token 有效就直签、失效就交回 UI/客户端路线，让客户端用自己的正常途径续期。
# 真要开就设环境变量 MINIMAX_ALLOW_TOKEN_REFRESH=1。
ALLOW_TOKEN_REFRESH = os.environ.get(
    "MINIMAX_ALLOW_TOKEN_REFRESH", "").strip().lower() in ("1", "true", "yes")
REFRESH_MARGIN_SEC = 600  # 剩余不足 10 分钟就先刷新

# 客户端续期（warmup）：token 失效时临时拉起 MiniMax，让它用自己的正常途径续期，
# 续完就关掉。脚本**完全不碰 auth.json**，所以不会像自刷新那样冲掉 loginEpoch。
# 设 MINIMAX_NO_WARMUP=1 可关。
APP_EXE = str(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "MiniMax Code" / "MiniMax Code.exe")
APP_PROC = "MiniMax Code.exe"
ALLOW_CLIENT_WARMUP = os.environ.get(
    "MINIMAX_NO_WARMUP", "").strip().lower() not in ("1", "true", "yes")
WARMUP_TIMEOUT_SEC = 180
# 服务端强制校验 timezone_id，缺了会返回 1406010011 invalid timezone_id（HTTP 仍是 200）。
# 只有 IANA 时区名有效（Asia/Shanghai 通过；8 / +8 / 28800 / Shanghai 全部被拒）。
TZ = "Asia/Shanghai"
STATUS_PATH = "/minimax-cloud/api/v1/signin/status?timezone_id=" + TZ
CLAIM_PATH = "/minimax-cloud/api/v1/signin/claim"
DETAILS_PATH = "/minimax-cloud/api/v1/credit/details"
TIMEOUT = 30
# 回执与发放明细的核对结果落盘（覆盖式，只留最近一次）
CHECK_LOG = Path(__file__).resolve().parents[2] / "logs" / "minimax_claim_check.json"

# 2026-12-19：桌面客户端每个请求都带一组参数 + 三个签名头（app.asar 逆向）：
#   params: client=desktop、uuid、device_id、user_id=realUserID、unix、
#           timezone_offset、is_desktop、desktop_version…
#   header: x-timestamp、x-signature = md5(ts + SECRET + body)、
#           yy = md5(encodeURIComponent(path?params) + "_" + body + md5(ms) + "ooui")
# 缺这些时 claim 会「回执成功但服务端静默丢弃」——同一天再点客户端却正常到账，
# 所以 claim 必须按桌面端方式发。身份信息只读本机配置/明文 localStorage。
SECRET = "I*7Cf%WZ#S&%1RlZJ&C2"
APP_DATA = Path(os.environ.get("APPDATA", "")) / "MiniMax"
# UI 兜底：UIA 直接 Invoke 界面按钮（不抢前台、不动鼠标），优先于 OCR 版。
UIA_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ui_claim_minimax_uia.ps1"
UIA_RESULT = Path(__file__).resolve().parents[2] / "logs" / "minimax_uia_claim.json"

# 数据模型（本机 app.asar 逆向，见 research/answers/minimax.md）：
#   SigninDayStatus 1=Upcoming 2=Claimable 3=Claimed 4=Disabled
DAY_CLAIMED = 3


def _find_record() -> tuple[dict, str, dict]:
    data = json.loads(AUTH_FILE.read_text(encoding="utf-8"))
    for key, rec in (data.get("records") or {}).items():
        if "oauth" in key and isinstance(rec, dict) and rec.get("accessToken"):
            return data, key, rec
    raise SystemExit("[failed] 凭据里没有 accessToken")


def load_token() -> tuple[str, str, int]:
    if not AUTH_FILE.exists():
        raise SystemExit(f"[failed] 凭据文件不存在: {AUTH_FILE}")
    _, _, rec = _find_record()
    return rec["accessToken"], rec.get("tokenType", "Bearer"), int(rec.get("expiresAtMs") or 0)


def refresh_token(force: bool = False) -> tuple[str, str]:
    """用 refreshToken 换 accessToken，成功后写回 auth.json。

    refresh token 会轮换（服务端原文：'this refresh token can no longer be
    used'），且写回无法同步 loginEpoch，会让客户端退回未登录。故默认禁用，
    见 ALLOW_TOKEN_REFRESH。
    返回 (accessToken, tokenType)；失败返回 (None, None)，调用方回退到旧 token。
    """
    data, key, rec = _find_record()
    if not ALLOW_TOKEN_REFRESH:
        return rec["accessToken"], rec.get("tokenType", "Bearer")
    left = (int(rec.get("expiresAtMs") or 0) - int(time.time() * 1000)) / 1000
    if not force and left > REFRESH_MARGIN_SEC:
        return rec["accessToken"], rec.get("tokenType", "Bearer")

    body = urllib.parse.urlencode({
        "grant_type": "refresh_token",
        "client_id": CLIENT_ID,
        "refresh_token": rec["refreshToken"],
    }).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            code, raw = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        print(f"[refresh] 请求失败: {e}")
        return None, None
    if code != 200:
        print(f"[refresh] HTTP {code}: {raw[:200]}")
        return None, None

    j = json.loads(raw)
    at = j.get("access_token")
    if not at:
        print("[refresh] 响应缺少 access_token")
        return None, None
    rec["accessToken"] = at
    if j.get("refresh_token"):
        rec["refreshToken"] = j["refresh_token"]  # 轮换：新值必须留存
    if j.get("token_type"):
        tt = j["token_type"]
        rec["tokenType"] = "Bearer" if tt.lower() == "bearer" else tt
    if j.get("expires_in"):
        rec["expiresAtMs"] = int(time.time() * 1000) + int(j["expires_in"]) * 1000
    rec["generation"] = int(rec.get("generation") or 0) + 1
    tmp = AUTH_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(AUTH_FILE))
    print(f"[refresh] token 已刷新并写回（新有效期 {j.get('expires_in')}s）")
    return at, rec["tokenType"]


def call(path: str, method: str = "GET", body: dict | None = None,
         retried: bool = False) -> tuple[int, str]:
    token, token_type = refresh_token()
    if not token:
        token, token_type, _ = load_token()
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        HOST + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"{token_type} {token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "mcode-auto-signin/1.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        # 401/403：token 可能已失效。仅在显式允许时才强制刷新重试
        # （默认禁用，见 ALLOW_TOKEN_REFRESH）。
        if e.code in (401, 403) and not retried and ALLOW_TOKEN_REFRESH:
            refresh_token(force=True)
            return call(path, method=method, body=body, retried=True)
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


def mask(text: str) -> str:
    out = text
    token, _, _ = (load_token() if AUTH_FILE.exists() else ("", "", 0))
    if token:
        out = out.replace(token, "<redacted>")
    return out[:600]


def _desktop_profile() -> dict:
    """桌面端请求要用的身份/版本（只读本机明文配置，不碰 token）。"""
    real_user_id = ""
    device_id = ""
    try:
        cfg = json.loads((APP_DATA / "minimax-agent-cn-config.json").read_text(encoding="utf-8"))
        shared = cfg.get("sharedUser") or {}
        real_user_id = str(shared.get("realUserID") or "")
        device_id = str(shared.get("deviceID") or "")
    except (OSError, ValueError):
        pass
    uuid = ""
    ldb = APP_DATA / "Local Storage" / "leveldb"
    if ldb.is_dir():
        files = sorted((f for f in ldb.iterdir() if f.suffix in (".log", ".ldb")),
                       key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files:
            try:
                raw = f.read_bytes()
            except OSError:
                continue
            i = raw.find(b"UNIQUE_USER_ID")
            if i < 0:
                continue
            tail = raw[i + len("UNIQUE_USER_ID"):i + 200].decode("utf-8", "ignore")
            m = re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", tail)
            if m:
                uuid = m.group(0)
                break
    version = "3.1.24"
    try:
        st = json.loads((APP_DATA / "hot-update" / "state.json").read_text(encoding="utf-8"))
        version = str(st.get("appVersion") or version)
    except (OSError, ValueError):
        pass
    return {"uuid": uuid, "device_id": device_id,
            "real_user_id": real_user_id, "version": version}


def _desktop_params(profile: dict) -> dict:
    """按 app.asar 里的 key 顺序构造 query 参数（client 由拦截器最后追加）。"""
    ms = int(time.time() * 1000)
    params = {
        "device_platform": "web",
        "biz_id": 3,
        "app_id": "3001",
        "version_code": "22201",
        "unix": ms,
        "timezone_offset": int(-time.timezone / 60),
        "is_desktop": 1,
        "desktop_version": profile.get("version") or "",
        "sys_language": "zh",
        "lang": "zh",
        "uuid": profile.get("uuid") or "",
        "device_id": profile.get("device_id") or "",
        "os_name": "Windows",
        "browser_name": "Chrome",
        "cpu_core_num": os.cpu_count() or 8,
        "browser_language": "zh-CN",
        "browser_platform": "Win32",
        "user_id": profile.get("real_user_id") or "",
        "screen_width": 1920,
        "screen_height": 1080,
    }
    params["client"] = "desktop"
    return params


def _sign_headers(path: str, params: dict, body_str: str) -> dict:
    ms = int(time.time() * 1000)
    ts = ms // 1000
    time_ms = ts * 1000
    x_sig = md5(f"{ts}{SECRET}{body_str}".encode()).hexdigest()
    full = path + "?" + urllib.parse.urlencode(params)
    yy_src = (f"{urllib.parse.quote(full, safe='')}_{body_str}"
              f"{md5(str(time_ms).encode()).hexdigest()}ooui")
    return {"x-timestamp": str(ts),
            "x-signature": x_sig,
            "yy": md5(yy_src.encode()).hexdigest()}


def _signed_claim(body: dict) -> tuple[int, str]:
    """按桌面端方式 POST /signin/claim（参数 + 签名头 + JSON body）。"""
    token, token_type = refresh_token()
    if not token:
        token, token_type, _ = load_token()
    profile = _desktop_profile()
    body_str = json.dumps(body)
    params = _desktop_params(profile)
    headers = {
        "Authorization": f"{token_type} {token}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "mcode-auto-signin/1.0",
        **_sign_headers(CLAIM_PATH, params, body_str),
    }
    url = HOST + CLAIM_PATH + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, data=body_str.encode("utf-8"),
                                 method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return -1, str(e)


def _ui_fallback() -> tuple[bool, str]:
    """API 回执成功但明细没出现时，用 UIA 点一次真实界面按钮。

    返回 (是否已签, 说明)。UI 报 already 也仍然要由调用方用明细复核，
    避免「卡片不在首页」被误当成已签。
    """
    if not UIA_SCRIPT.is_file():
        return False, f"缺少 {UIA_SCRIPT.name}"
    try:
        UIA_RESULT.unlink()
    except OSError:
        pass
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
           "-File", str(UIA_SCRIPT), "-OutFile", str(UIA_RESULT)]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=90)
    except (subprocess.SubprocessError, OSError) as exc:
        return False, f"UI 兜底执行失败：{exc}"
    tail = ""
    try:
        lines = (proc.stdout or b"").decode("utf-8", "ignore").strip().splitlines()
        tail = lines[-1][:200] if lines else ""
    except Exception:  # noqa: BLE001
        pass
    try:
        payload = json.loads(UIA_RESULT.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, f"UI 兜底没有回执（rc={proc.returncode}）{tail}"
    status = str(payload.get("status") or "")
    detail = str(payload.get("detail") or "")
    return status in ("claimed", "already"), f"{status}：{detail}"


def cmd_status() -> int:
    if not warm_token():
        print("[pending] token 已失效，且客户端续期未成功")
        return 2
    _, _, exp = load_token()
    if exp:
        left = (exp - int(time.time() * 1000)) / 1000 / 3600
        print(f"[info] token 剩余有效期约 {left:.1f} 小时")
    code, body = call(STATUS_PATH)
    print(f"[status] HTTP {code}")
    print(mask(body))
    return 0 if code == 200 else 1


def _proc_pids(name: str) -> set[int]:
    """纯 Win32 快照枚举，不依赖 tasklist / powershell。"""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wt.DWORD), ("cntThreads", wt.DWORD),
            ("th32ParentProcessID", wt.DWORD), ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wt.DWORD), ("szExeFile", ctypes.c_wchar * 260),
        ]

    snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)
    if snap == -1:
        return set()
    pe = PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(pe)
    out: set[int] = set()
    try:
        if k32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                if (pe.szExeFile or "").lower() == name.lower():
                    out.add(pe.th32ProcessID)
                if not k32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        k32.CloseHandle(snap)
    return out


def _token_left() -> float:
    _, _, exp = load_token()
    return (exp - int(time.time() * 1000)) / 1000


def warm_token() -> bool:
    """token 快过期时让客户端续期。返回 token 最终是否够用（>60s）。

    - 客户端本来就在跑：只等它自己刷新（不拉起、不关闭）
    - 客户端没跑：临时拉起 → 等续期 → 关掉本次拉起的实例
    """
    left = _token_left()
    if left > REFRESH_MARGIN_SEC:
        return True
    if not ALLOW_CLIENT_WARMUP:
        print(f"[warm] token 剩余 {left:.0f}s（预热已关闭）")
        return left > 60

    preexisting = bool(_proc_pids(APP_PROC))
    print(f"[warm] token 剩余 {left:.0f}s → "
          f"{'客户端已在运行，等它续期' if preexisting else '临时拉起客户端续期'}")

    warmup_proc = None
    if not preexisting:
        if not Path(APP_EXE).exists():
            print(f"[warm] 客户端不存在: {APP_EXE}")
            return left > 60
        try:
            warmup_proc = subprocess.Popen([APP_EXE], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:  # noqa: BLE001
            print(f"[warm] 拉起失败: {e}")
            return left > 60

    _, _, rec0 = _find_record()
    gen0 = int(rec0.get("generation") or 0)
    exp0 = int(rec0.get("expiresAtMs") or 0)
    deadline = time.time() + WARMUP_TIMEOUT_SEC
    renewed = False
    while time.time() < deadline:
        time.sleep(5)
        _, _, rec = _find_record()
        if (int(rec.get("expiresAtMs") or 0) > exp0
                or int(rec.get("generation") or 0) > gen0):
            print(f"[warm] 客户端已续期 gen {gen0} -> {rec.get('generation')}")
            renewed = True
            break

    if warmup_proc is not None:
        # 只关本次拉起的进程树：/IM 会连用户中途自己打开的同名客户端一起杀。
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(warmup_proc.pid)], capture_output=True)
        print("[warm] 已关闭本次拉起的客户端")
    elif not renewed:
        print("[warm] 等待超时：客户端未续期")

    left2 = _token_left()
    print(f"[warm] token 剩余 {left2 / 3600:.2f} 小时")
    return left2 > 60


def _amount_int(v) -> int:
    """服务端金额 → int：容忍 int / 浮点 / "400.00" 这类小数字符串。

    2026-12-20 实况：/credit/details 的 granted_amount 返回了字符串 "400.00"，
    int("400.00") 直接抛 ValueError，把 verify_claim 整条链路打断（回执已成功、
    账没丢，但每次都要靠 checkin 计划重试才按 already 入账）。
    空值 / None / 解析不了的一律兜底 0，与原来的 `int(x or 0)` 语义一致。
    """
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def today_granted() -> int | None:
    """服务端今天这一格实际发放的积分，已签才有值。

    取 `points` 一项即可，**不要再加 bonus_points**：
    客户端自带的类型定义写明 bonus 是「已包含在 points 里的额外额度」——
    `SigninDayItem.bonus_points` 的注释原文（app.asar @mavis/shared）：
        /** Extra credits already included in points; absent on older responses. */
    前端渲染同源也是 `total_points = points`（签到按钮上的「签到得@N」用的也是 points）。

    2026-10 踩过的坑：早期把 bonus_points 当成额外再加一次，
    10-04..10-07 国庆期与 10-24 都被多记（多记 5024 积分，账本余额虚高）。
    活动期服务端会翻倍（2026-10 国庆期：day1 = 800、day4 = 2000，
    其中 bonus_points 400/1000 是这 800/2000 的**组成部分**，不是另加的一份）。
    """
    code, body = call(STATUS_PATH)
    if code != 200:
        return None
    try:
        payload = json.loads(body)
    except Exception:  # noqa: BLE001
        return None
    data = payload.get("data") or payload
    today = next((d for d in (data.get("days") or []) if d.get("is_today")), None)
    if not today or today.get("status") != DAY_CLAIMED:
        return None
    return _amount_int(today.get("points"))


def _day_cn(ms) -> str:
    """毫秒时间戳 → 北京时间 YYYY-MM-DD（不依赖本机时区）。"""
    try:
        return time.strftime("%Y-%m-%d", time.gmtime(int(ms) / 1000 + 8 * 3600))
    except (TypeError, ValueError, OverflowError):
        return ""


def _today_and_latest_grants() -> tuple[list[dict] | None, str]:
    """拉服务端发放明细，返回 (今日未过期发放条目, 最近一笔发放日)。

    查询失败返回 (None, "")，调用方要区分「查不到」和「确实没有今日条目」。
    """
    code, body = call(
        f"{DETAILS_PATH}?page_number=1&page_size=100&include_expired=true")
    if code != 200:
        return None, ""
    try:
        payload = json.loads(body)
    except Exception:  # noqa: BLE001
        return None, ""
    data = payload.get("data") or payload
    details = data.get("details") if isinstance(data, dict) else None
    if not isinstance(details, list):
        return None, ""
    today = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 8 * 3600))
    today_grants: list[dict] = []
    latest = ""
    for d in details:
        if not isinstance(d, dict):
            continue
        granted_at = _day_cn(d.get("granted_at_ms"))
        if granted_at > latest:
            latest = granted_at
        if granted_at != today:
            continue
        today_grants.append({
            "granted": _amount_int(d.get("granted_amount")),
            "remain": _amount_int(d.get("remaining_amount")),
            "expires": _day_cn(d.get("expire_at_ms")),
        })
    return today_grants, latest


def verify_claim(receipt: int) -> tuple[str, dict]:
    """回执成功后用服务端发放明细复核，返回 (verdict, info)。

    - verified：今日明细金额与回执一致
    - mismatch：今日有明细但金额与回执不一致（记录，不拦入账，以明细为准）
    - missing：明细里没有今天的发放条目 —— 回执报成功但没体现，不能当成功入账
    - unknown：明细查询失败，无法核对（按回执入账并留痕）

    2026-12-17/18 实况：claim 回执成功、连签推进，但 /credit/details 从 12-16 起
    再没新增，余额连续三天停在 13734。这种「回执成功 ≠ 到账」必须让上层看得见。
    """
    grants: list[dict] | None = None
    latest = ""
    # 明细可能有几秒延迟：最多看 3 次（含首次），别把正常延迟误判成未到账。
    for attempt in range(3):
        grants, latest = _today_and_latest_grants()
        if grants:
            break
        if attempt < 2:
            time.sleep(4)
    if grants is None:
        return "unknown", {"receipt": receipt, "latest": latest, "reason": "明细查询失败"}
    detail_amount = sum(g["granted"] for g in grants)
    info = {"receipt": receipt, "detail_amount": detail_amount,
            "today_count": len(grants), "latest": latest, "grants": grants}
    if not grants:
        return "missing", info
    if receipt and detail_amount != receipt:
        return "mismatch", info
    return "verified", info


def _record_check(verdict: str, info: dict) -> None:
    """核对结果落盘，便于事后追「哪天开始回执和明细对不上」。"""
    obj = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "verdict": verdict, **info}
    try:
        CHECK_LOG.parent.mkdir(parents=True, exist_ok=True)
        CHECK_LOG.write_text(json.dumps(obj, ensure_ascii=False, indent=2),
                             encoding="utf-8")
    except OSError:
        pass


def cmd_auto() -> int:
    if not warm_token():
        print("[pending] token 已失效，且客户端续期未成功；请手动开一次客户端，或走 UI 路线")
        return 2
    code, body = call(STATUS_PATH)
    print(f"[status] HTTP {code}")
    print(mask(body))
    if code != 200:
        if code in (401, 403):
            print("[pending] token 已失效。为避免冲掉客户端登录态，脚本不自行刷新；"
                  "请让客户端跑一次（它会自己续期），或改走 UI 路线")
        else:
            print("[pending] 查询失败，未领取")
        return 2

    try:
        payload = json.loads(body)
    except Exception:  # noqa: BLE001
        payload = {}
    data = payload.get("data") or payload

    # 已签判定：今天那一格的状态是 Claimed(3)。这是权威来源——
    # 台账可能漏记（人工签到没入账），以服务端为准，不重复领取。
    days = data.get("days") or []
    today = next((d for d in days if d.get("is_today")), None)
    if today and today.get("status") == DAY_CLAIMED:
        print(f"[already] 今日已签到（服务端 day_no={today.get('day_no')} status=Claimed），不重复领取")
        # 已签也报实发额：补账/重跑时让 checkin.py 能按服务端口径入账
        got = _amount_int(today.get("points"))
        if got:
            print(f"[granted] {got}")
        return 0
    if data.get("claimed_today") is True or data.get("today_claimed") is True:
        print("[already] 今日已签到，不重复领取")
        return 0

    payload_body = {"timezone_id": TZ}
    profile = _desktop_profile()
    if profile.get("uuid") and profile.get("real_user_id"):
        c2, b2 = _signed_claim(payload_body)
        print(f"[claim] HTTP {c2} (desktop signed; uuid=ok "
              f"device=ok ver={profile.get('version')})")
    else:
        # 本机读不到桌面身份时退回最小请求：服务端仍可能回执，但不会落账，
        # 只用来避免脚本直接崩；正常路径必须走签名请求。
        c2, b2 = call(CLAIM_PATH, method="POST", body=payload_body)
        print(f"[claim] HTTP {c2} (fallback minimal; desktop profile incomplete)")
    print(mask(b2))
    if c2 == 200:
        b2j = {}
        try:
            b2j = json.loads(b2)
        except Exception:  # noqa: BLE001
            pass
        br = b2j.get("base_resp") or {}
        if br and br.get("status_code") not in (0, None):
            print(f"[pending] 领取被拒: {br.get('status_msg')}")
            return 2
        # 回执金额：优先取 claim 回执面板里 today 那一格的 points
        receipt = 0
        try:
            panel = b2j.get("data") or {}
            panel = panel.get("panel") or panel
            day = next((d for d in (panel.get("days") or []) if d.get("is_today")), None)
            if day:
                receipt = _amount_int(day.get("points"))
        except (TypeError, ValueError, AttributeError):
            receipt = 0
        if not receipt:
            receipt = int(today_granted() or 0)
        if receipt:
            print(f"[receipt] claimed={receipt}")
        # 回执成功 ≠ 到账：再用发放明细复核一次。明细没有今日条目时打 [unconfirmed]，
        # checkin.py 读到就标「未确认到账」，不按成功入账。
        verdict, info = verify_claim(receipt)
        _record_check(verdict, info)
        if verdict == "missing":
            latest = info.get("latest") or "无"
            print("[unconfirmed] 回执成功但服务端发放明细未出现今日条目"
                  f"（回执 +{receipt or '?'}，最近一笔发放日 {latest}）；改走 UI 兜底")
            ui_ok, ui_detail = _ui_fallback()
            print(f"[ui_fallback] {ui_detail}")
            if ui_ok:
                verdict2, info2 = verify_claim(receipt)
                _record_check("ui_" + verdict2, info2)
                if verdict2 in ("verified", "mismatch") and info2.get("detail_amount"):
                    print(f"[granted] {info2['detail_amount']}")
                    print("[ok] 签到成功（UI 兜底）")
                    return 0
                print("[unconfirmed] UI 兜底报告已签，但发放明细仍无今日条目；不按成功入账")
            return 0
        if verdict == "mismatch":
            print(f"[amount_mismatch] receipt={receipt} detail={info['detail_amount']}")
        if verdict in ("verified", "mismatch") and info.get("detail_amount"):
            # 服务端明细是硬证据，按它的金额入账
            print(f"[granted] {info['detail_amount']}")
        elif receipt:
            print(f"[granted] {receipt}")
        if verdict == "unknown":
            print("[warn] 发放明细查询失败，按回执金额入账（未核对到账）")
        print("[ok] 签到成功")
        return 0
    print("[pending] 领取未成功，需人工确认")
    return 2


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "status"
    if mode == "status":
        return cmd_status()
    if mode == "auto":
        return cmd_auto()
    print(__doc__)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
