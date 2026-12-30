from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from . import interaction
from . import journal
from . import ledger
from . import plan as plan_mod
from . import trace
from . import board
from .catalog import accounts, find_account, threshold_ratio
from .gate import Decision, run_gate
from .ui_claim import claim as ui_claim, has_ui_route, skip_ui

# Repo root, so catalog.yaml never has to hardcode a checkout path.
REPO_ROOT = Path(__file__).resolve().parent.parent

# 对账开关：SKIP_SYNC 只关对账；SKIP_EXTERNAL（测试用）连带关——
# 对账命令同样是 external 命令，测试里不该真联网。
SYNC_SKIP_ENV = "AGENT_CREDIT_SKIP_SYNC"
# 对账命令用这个退出码表示「客户端正在使用中，主动让位」——不是失败。
SYNC_DEFERRED_EXIT = 4
# UI 签到组只共享一次用户空闲闸门：通过后 Qoder/MonkeyCode 的内部等待跳过。
# Trae/AutoClaw/LobsterAI 本来没有重复等待，但同属这组，活跃时一起留 pending。
UI_IDLE_ACCOUNTS = {
    "trae", "autoclaw", "lobsterai", "qodercn", "monkeycode_credit",
    "xiaohuanxiong",
}
# 兼容旧调用：checkin 内部已改用 interaction 的空闲闸门，这两个常量仅保留给
# 历史脚本/测试引用，不再参与判定。
SHARED_UI_IDLE_WAIT_SEC = 300
SHARED_UI_IDLE_THRESHOLD_SEC = 60
SHARED_IDLE_DONE_ENV = "AGENT_CREDIT_SHARED_IDLE_DONE"

# 本次进程最近一次启动闸门结论（CLI 汇总/测试用；没跑到闸门时为 None）。
last_gate: Decision | None = None


@dataclass
class CheckinResult:
    account_id: str
    name: str
    # ok | skipped | pending | failed | login_expired | manual
    # manual = 需要人工处理（如小浣熊滑块验证），不是普通故障；汇总/退出码按待办处理。
    status: str
    detail: str
    amount: int = 0
    # 结果产生时刻：汇总打印时能看出这一条是在第几秒落定的
    at: float = field(default_factory=time.time)
    # 因为主人在用电脑而让位、等空闲后可以自动续跑（_daily_chain 读这个标记）
    deferred: bool = False
    # 领取正常但本轮对账被主动跳过（客户端正在使用中），同样等后续补齐
    sync_deferred: bool = False


def _missing_requires(acc: dict[str, Any]) -> str:
    """catalog 可选字段 requires：签到/对账依赖的本地路径列表。

    全部存在才允许跑；任一缺失自动跳过——客户端装没装由脚本探测，
    不需要人工改 claim_policy（2026-11-15 MonkeyCode 本机未装时引入）。
    路径支持 %ENV% 变量（与 catalog 里 command 同款风格，expandvars 可展开）。
    返回缺失路径的拼接串（空串 = 依赖齐全）。
    """
    reqs = acc.get("requires") or []
    if isinstance(reqs, str):
        reqs = [reqs]
    missing = []
    for req in reqs:
        path = os.path.expandvars(str(req))
        if not os.path.exists(path):
            missing.append(path)
    return "；".join(missing)


def _should_claim(acc: dict[str, Any], data: dict[str, Any], on: date) -> tuple[bool, str]:
    # 签到计划（checkin-plan.yaml）优先：今日停用 / 时间窗外连客户端都不起，
    # 也不看台账与策略。返回的串自带「今日停用」/「不在时间窗」前缀，直接进
    # 汇总与看板（status=skipped，不是 pending/failed，不进 UI 重试队列）。
    plan_reason = plan_mod.blocked_reason(acc["id"], on)
    if plan_reason:
        return False, plan_reason
    policy = acc.get("claim_policy")
    if policy in ("never_auto", "monthly") or acc.get("claim_mode") == "never":
        return False, "不自动领取"
    missing = _missing_requires(acc)
    if missing:
        return False, f"客户端依赖缺失，自动跳过：{missing}"
    if ledger.claimed_on(data, acc["id"], on):
        return False, "今日已签"
    if policy == "below_threshold":
        cap = acc.get("cap") or 0
        if not isinstance(cap, int) or cap <= 0:
            return False, "上限未测出，跳过"
        rem = ledger.remaining(data, acc["id"], on)
        if rem >= cap * threshold_ratio():
            return False, f"余额 {rem} 高于阈值，跳过"
    if policy in ("always", "below_threshold"):
        return True, "应签"
    return False, f"未知策略 {policy}"


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _chain_state(phase: str, note: str = "") -> None:
    """给计划任务链留阶段心跳：区分「等键鼠空闲」和「正在执行」。

    计划任务只会显示 Running，等 5 分钟和卡死看起来一模一样；写一份带
    时间戳的 phase，`credit.py status` 就能说清楚现在到底在等还是在跑。
    """
    try:
        path = REPO_ROOT / "logs" / "chain_state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({
            "date": time.strftime("%Y-%m-%d"),
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "pid": os.getpid(),
            "phase": phase,
            "note": note,
        }, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _run_external(acc: dict[str, Any]) -> tuple[bool, str, str]:
    """返回 (ok, detail, stdout)。stdout 交给 _parse_granted 提取实发额。"""
    command = (acc.get("command") or "").strip()
    if not command:
        return False, "未配置 command，改按手签处理", ""
    # {REPO} = 本仓库根目录。让 catalog.yaml 不必写死检出路径，
    # 换机器/ 换目录都能直接用。%USERPROFILE% 等由 cmd 自行展开。
    command = command.replace("{REPO}", str(REPO_ROOT))
    if os.environ.get("AGENT_CREDIT_SKIP_EXTERNAL", "").strip().lower() in ("1", "true", "yes"):
        return False, "外部命令已跳过（AGENT_CREDIT_SKIP_EXTERNAL）", ""
    # 实时转发：以前是 capture_output，黑框里几十秒没有任何动静，
    # 看不出是卡住还是在跑（monkeycode 的 UI 签到尤其慢）。
    # 2026-10-25：超时改为按账户可配（catalog 的 command_timeout，默认 60s）。
    # MiniMax 的 token 续期 warmup 内部上限就是 180s，写死 60s 会把正在续期的
    # 客户端连同脚本一起杀掉——10-25 00:02 那轮就是这么漏签的。
    try:
        timeout = int(acc.get("command_timeout") or 60)
    except (TypeError, ValueError):
        timeout = 60
    rc, out = trace.stream(command, shell=True, label=acc["id"], timeout=timeout)
    if rc is None:
        return False, f"外部命令超时（{timeout}s）", out
    if rc != 0:
        # 把脚本最后一行输出带出来，否则只看得到退出码，没法判断是没活动还是真失败
        tail = out.strip().splitlines()
        last = tail[-1][:200] if tail else ""
        detail = f"外部命令失败 exit={rc}"
        if last:
            detail += f" | {last}"
        # 401 是登录态问题，不是脚本/选择器问题：把动作写清楚，
        # 免得下次又去翻 vendor 代码。WorkBuddy 10-25 就是这种情况。
        if "AUTH_REJECTED" in (out or ""):
            detail = ("登录态被服务端拒绝（HTTP 401）：请在客户端重新登录后重试；"
                      "本次未签到 | " + detail)
        return False, detail, out
    return True, "外部命令成功", out


def _parse_granted(out: str) -> int | None:
    """外部脚本可用 `[granted] N` 上报服务端实发额。

    catalog 的 daily_amount 是常额，活动期服务端会翻倍（MiniMax 国庆期
    day4 实发 3000 vs 常额 400），按常额入账会让账本比实际少一大截。
    脚本上报多少就记多少。
    """
    m = re.search(r"\[granted\]\s*(\d+)", out or "")
    if not m:
        return None
    v = int(m.group(1))
    return v or None


def _marker_line(out: str, tag: str) -> str:
    """取外部脚本输出里第一条带指定标记的行（用于 [unconfirmed] 等契约）。

    只取这一行、截断到 300 字符：标记行的内容自带数值，直接进 detail/trace
    就能看出「回执多少、明细多少」，不必再翻整份 stdout。
    """
    for line in (out or "").splitlines():
        if tag in line:
            return line.strip()[:300]
    return ""


def _manual_line(out: str) -> str:
    """外部脚本的 `MANUAL: ...` 契约：需要人工处理（如滑块验证），不是失败。

    有这行就别再回落到 UI 兜底：兜底那一路多半也点不动（例如今天已经领过、
    按钮已消失），最后只会冒出一条 failed 把 manual 盖掉。
    """
    line = _marker_line(out, "MANUAL:")
    return line.split("MANUAL:", 1)[1].strip() if line else ""


def _unconfirmed_final(out: str) -> str:
    """[unconfirmed] 是否仍是最终结论（之后没有成功标记）。

    2026-12-22 实况：MiniMax 回执成功但明细没出 → 脚本打印 [unconfirmed] 改走
    UI 兜底 → 兜底点击成功、明细补出今日条目 → 又打印 [granted] 1000 与
    [ok] 签到成功（UI 兜底）。旧逻辑只要看到过 [unconfirmed] 就判 pending，
    把这次已到账的成功又记成「未确认到账」（当天 sync 已入账 1000 却 pending）。
    现在：[unconfirmed] 之后还有 [granted] 且 [ok]/签到成功 → 不算未确认，按成功走。
    """
    lines = (out or "").splitlines()
    idx = None
    for i, line in enumerate(lines):
        if "[unconfirmed]" in line:
            idx = i
    if idx is None:
        return ""
    tail = "\n".join(lines[idx + 1:])
    if "[granted]" in tail and ("[ok]" in tail or "签到成功" in tail):
        return ""
    return lines[idx].strip()[:300]


def _external_already(out: str) -> bool:
    """外部脚本是否报告「今日已签」（跨机器/重跑时抢输的那台会走到这里）。

    WorkBuddy 的 JSON 是 "result": "ALREADY"；MiniMax 打的是 [already] 前缀。
    两种都按已签到处理：正常入账 + 打标记，不再落 pending。
    """
    text = out or ""
    return "[already]" in text or bool(
        re.search(r'"result"\s*:\s*"ALREADY"', text, re.IGNORECASE))


def checkin(
    only: str | None = None,
    data: dict[str, Any] | None = None,
    on: date | None = None,
    *,
    gate_sec: int | None = None,
    gate_enabled: bool = True,
) -> tuple[list[CheckinResult], dict[str, Any]]:
    global last_gate

    last_gate = None
    on = on or ledger.today()
    data = data or ledger.load()
    targets = [find_account(only)] if only else accounts()
    # 计划只改本轮副本，不动 catalog 缓存：timeout/retry 覆盖 + 执行顺序。
    targets = [dict(acc) for acc in targets]
    for acc in targets:
        ov = plan_mod.overrides(acc["id"])
        if "timeout" in ov:
            acc["command_timeout"] = ov["timeout"]
        if "retry" in ov:
            acc["_retry"] = ov["retry"]
    targets.sort(key=plan_mod.sort_key)
    results: list[CheckinResult] = []
    trace.init()
    trace.note(f"开始签到 {on.isoformat()}，共 {len(targets)} 个账户")
    journal.flow("checkin_start", on=on, only=only, targets=len(targets))

    shared_ui_idle: bool | None = None
    ui_yielded = False
    os.environ.pop(SHARED_IDLE_DONE_ENV, None)

    # 启动闸门只问一次，且只在今天确实有 UI 账户要签时才问。
    # 无人值守（计划任务隐藏窗口）直接放行，不再等主人空闲 5 分钟。
    ui_due = [
        acc for acc in targets
        if acc["id"] in UI_IDLE_ACCOUNTS and _should_claim(acc, data, on)[0]
    ]
    gate: Decision | None = None
    if ui_due:
        gate = run_gate(gate_sec, enabled=gate_enabled,
                        ui_names=[acc["name"] for acc in ui_due])
        last_gate = gate

    # 开跑前记住主人原来的前台窗口/光标；UI 组结束后安全还回去
    # （用户仍在操作时 restore() 会主动放弃，绝不抢焦点）。
    guard = interaction.ForegroundGuard() if ui_due else None
    if guard:
        guard.capture()
    idle_threshold, idle_wait, yield_wait = interaction.ui_idle_settings()
    # 只有无人值守才需要「等主人离开键鼠」：交互式（按 Y / 倒计时结束）主人
    # 就在旁边，直接开始并保留原来的立即执行体验。
    unattended = (os.environ.get("AGENT_CREDIT_GATE_UNATTENDED") == "1"
                  or (gate is not None and gate.source == "unattended"))

    for i, acc in enumerate(targets, 1):
        tag = f"{i}/{len(targets)} {acc['id']}"
        should, reason = _should_claim(acc, data, on)
        if not should:
            results.append(CheckinResult(acc["id"], acc["name"], "skipped", reason))
            trace.note(f"{acc['name']} 跳过：{reason}", label=tag)
            continue

        # UI 签到组只等一次：主人按 Y/Enter 已明确授权就直接开始；N=今天整组
        # 跳过；其余情况（无人值守 / 倒计时超时 / legacy）统一等键鼠连续空闲，
        # 避免 00:00 到点时主人正在用电脑被抢前台。等不到就把整组让位。
        if acc["id"] in UI_IDLE_ACCOUNTS:
            if shared_ui_idle is None:
                if gate is not None and gate.skip_ui:
                    shared_ui_idle = False
                elif gate is not None and gate.start_now and gate.source == "key":
                    shared_ui_idle = True
                    os.environ[SHARED_IDLE_DONE_ENV] = "1"
                    trace.note("UI 空闲闸门：主人已确认，直接开始")
                elif unattended:
                    _chain_state(
                        "waiting_idle",
                        f"等键鼠连续空闲 {int(idle_threshold)}s（最多 {int(idle_wait)}s）")
                    decided = interaction.wait_for_idle(
                        idle_threshold, idle_wait, label="UI 签到")
                    shared_ui_idle = decided.ok
                    if shared_ui_idle:
                        _chain_state("running_ui", "UI 签到执行中")
                        os.environ[SHARED_IDLE_DONE_ENV] = "1"
                        trace.note(
                            f"UI 空闲闸门：已连续 {decided.idle:.0f}s 无输入，"
                            f"等待 {decided.waited:.0f}s 后开始")
                    else:
                        _chain_state("deferred", "主人仍在操作，UI 组让位")
                        trace.note(
                            f"UI 空闲闸门：等待 {decided.waited:.0f}s 仍活跃，"
                            f"UI 组让位（等空闲后自动续跑）")
                else:
                    shared_ui_idle = True
                    os.environ[SHARED_IDLE_DONE_ENV] = "1"
                    trace.note("UI 空闲闸门：交互式运行，直接开始")
            # 组内每开一家前再复查：主人中途回来就先让 yield_wait 秒，
            # 仍活跃则本轮剩余 UI 账户全部让位，绝不在主人眼皮底下继续搬窗口。
            if unattended and shared_ui_idle and not ui_yielded and not interaction.user_is_quiet(5.0):
                _chain_state("waiting_idle", f"{acc['name']} 开跑前复查空闲")
                settled = interaction.wait_for_idle(
                    5.0, yield_wait, label=f"UI/{acc['id']}")
                if not settled.ok:
                    _chain_state("deferred", f"{acc['name']} 让位，剩余 UI 组留待续跑")
                    ui_yielded = True
                    trace.note(
                        f"{acc['name']} 开跑前检测到主人回来操作，"
                        f"剩余 UI 签到全部让位（稍后自动续跑）")
            if not shared_ui_idle or ui_yielded:
                skip_by_owner = gate is not None and gate.skip_ui
                if skip_by_owner:
                    pending_reason = "主人按 N/Esc 跳过今天的 UI 签到；本次未启动客户端、未点击"
                elif shared_ui_idle:
                    pending_reason = ("主人正在使用电脑，已让出前台；"
                                      "本轮未启动客户端，等空闲后自动续跑")
                else:
                    pending_reason = ("主人持续在用电脑，UI 签到已推迟；"
                                      "本轮未启动客户端，等空闲后自动续跑")
                results.append(CheckinResult(
                    acc["id"], acc["name"], "pending", pending_reason,
                    deferred=not skip_by_owner))
                trace.note(f"{acc['name']} 跳过：{pending_reason}", label=tag)
                continue

        mode = acc.get("claim_mode") or "manual"
        trace.note(f"{acc['name']} 开始（{reason}，mode={mode}）", label=tag)
        command = (acc.get("command") or "").strip()
        if command or mode == "external":
            # 计划里的 retry 只覆盖外部命令（UI 路线自带等待/让位，重跑代价太大）。
            attempts = 1 + int(acc.get("_retry") or 0)
            for attempt in range(1, attempts + 1):
                ok, detail, out = _run_external(acc)
                if ok or attempt >= attempts:
                    break
                trace.note(f"{acc['name']} 外部命令失败，按计划重试 "
                           f"{attempt}/{attempts - 1}：{detail}", label=tag)
            if ok:
                # 回执成功 ≠ 到账。外部脚本可用 [unconfirmed] 声明「服务端发放明细
                # 里没有今日这笔」——这时不能照常记账，标成未确认到账等下一轮/次日
                # 对账复核（MiniMax 2026-12-17/18 连签成功但余额不动的实况）。
                unconfirmed = _unconfirmed_final(out)
                if unconfirmed:
                    results.append(CheckinResult(
                        acc["id"], acc["name"], "pending",
                        f"未确认到账：{unconfirmed}"))
                    trace.note(f"{acc['name']} 未确认到账：{unconfirmed}", label=tag)
                    continue
                mismatch = _marker_line(out, "[amount_mismatch]")
                if mismatch:
                    detail = f"{detail}；{mismatch}"
                already = _external_already(out)
                if already and _ledger_mirrors_today(data, acc["id"], on):
                    # 服务端当日明细已由对账镜像进台账：只补连签，不再记一笔。
                    streak = ledger.mark_claimed(data, acc["id"], on)
                    results.append(CheckinResult(
                        acc["id"], acc["name"], "ok",
                        f"{detail}；台账已有服务端当日明细，未重复入账；连签 {streak}"))
                    trace.note(f"{acc['name']} 已确认到账且台账已有同步镜像，未重复入账",
                               label=tag)
                    continue
                results.append(_grant_success(
                    acc, data, on, detail,
                    override=_parse_granted(out),
                    already=already))
                continue
            manual = _manual_line(out)
            if manual:
                # 2026-12-30 实况：小浣熊网页端点了「领取积分」后弹出滑块，脚本按红线
                # 停手并打 MANUAL；随后客户端兜底因为「已领过、找不到按钮」报 failed，
                # 把 manual 覆盖成失败。卡在滑块不是故障、也不是「已失败」——它是
                # 需要人工拖一次，本轮到这里就停（仍会如实入账，由对账负责）。
                results.append(CheckinResult(acc["id"], acc["name"], "manual", manual))
                trace.note(f"{acc['name']} 需要人工处理（外部命令）：{manual}", label=tag)
                continue
            if "未配置 command" in detail or "外部命令已跳过" in detail:
                if mode != "ui":
                    mode = "manual"
            elif mode == "ui" and not has_ui_route(acc["id"]):
                # 声明了 ui 却**根本没有 UI 配方**，此时回落到 UI 路由只是走一条
                # 死路，还会报出「无 UI 配方」把外部命令的真实失败原因盖掉
                # （2026-10-11 MonkeyCode 上午的失败就是这样被掩盖的，白查一轮）。
                # 直接如实上报外部命令的失败。
                status = "pending" if "exit=2" in detail else "failed"
                results.append(
                    CheckinResult(acc["id"], acc["name"], status,
                                  f"外部命令失败，且该账户没有 UI 路径可回落：{detail}")
                )
                continue
            elif mode == "ui":
                # External route failed (expired token / endpoint change) and a UI
                # route exists. Fall through to it instead of declaring failure --
                # the UI route is the designated fallback and may still succeed.
                pass
            else:
                # 退出码约定与 CLI 全局一致：0 完成 / 2 待手签 / 其它失败。
                # 服务端未下发签到活动这类「今天确实没签到」的情况退出 2，
                # 它是 pending 不是故障——误报成 failed 会掩盖真正的问题。
                if "exit=2" in detail:
                    results.append(
                        CheckinResult(acc["id"], acc["name"], "pending", f"（待手签）{detail}")
                    )
                    continue
                results.append(CheckinResult(acc["id"], acc["name"], "failed", detail))
                continue

        if mode == "ui":
            if skip_ui():
                results.append(
                    CheckinResult(acc["id"], acc["name"], "pending", "已跳过 UI 签到（AGENT_CREDIT_SKIP_UI）")
                )
                continue
            # 主人按 N 后，外部直签失败也别回落到 UI：那同样会开客户端/搬窗口。
            # MiniMax 这类「external 为主、UI 兜底」的账户只有走到这里才会被拦住。
            if gate is not None and gate.skip_ui:
                results.append(CheckinResult(
                    acc["id"], acc["name"], "pending",
                    "主人按 N/Esc 跳过今天的 UI 签到；外部直签未成功，本次未启动客户端、未点击"))
                trace.note(f"{acc['name']} 跳过：主人按 N/Esc，UI 兜底也不走", label=tag)
                continue
            ok, detail, claim_state = ui_claim(acc["id"])
            if claim_state == "skip":
                # 2026-12-19：AutoClaw 1.20.0 起客户端已无「每日签到」入口（活动页只有
                # 近期活动/使用灵感，积分详情只有「每日签到奖励」明细、没有按钮）。
                # 脚本按图判 skip。这既不是待办也不是故障：不落 pending、不进
                # _ui_retry 队列（它只重试 pending/deferred，见 scripts\_ui_retry.ps1），
                # 看板显示「已下线」；到账仍由积分详情明细采集对账。
                results.append(CheckinResult(
                    acc["id"], acc["name"], "skipped", f"签到入口已下线：{detail}"))
                trace.note(f"{acc['name']} 签到入口已下线：{detail}", label=tag)
                continue
            if claim_state == "manual":
                # 需要人工处理（例如小浣熊滑块验证）：脚本按红线停手，这不是故障。
                # 单独记 manual，汇总/退出码按「待办」处理，别混进 failed 掩盖真问题。
                results.append(CheckinResult(
                    acc["id"], acc["name"], "manual", detail))
                trace.note(f"{acc['name']} 需要人工处理：{detail}", label=tag)
                continue
            if not ok and ("登录态失效" in detail or "login_expired" in detail):
                # 401/403 是登录态问题，不是「今天没签上」。单独报 login_expired，
                # 别混进 pending/failed，也不提示「手动签到 100」误导主人。
                results.append(CheckinResult(
                    acc["id"], acc["name"], "login_expired",
                    f"登录态失效：{detail}。请重新登录 {acc['name']} 后再签到"))
                continue
            if ok:
                # UI 脚本也可以用 detail 里的 `[granted] N` 上报实发额
                # （Trae 靠菜单余额差算出来）。catalog 的 daily_amount 是预估，
                # 服务端活动期随时会调：Trae 的免费日额度 2026-09-30 就从 150 变 100，
                # 按常额入账会连续多记。上报多少就记多少。
                already = claim_state == "already"
                if already and _ledger_mirrors_today(data, acc["id"], on):
                    # 服务端明细已由对账镜像进台账（今天这笔已经在账上）：只补
                    # 连签标记，不再加一笔——否则「服务端已到账 + UI 脚本判 already」
                    # 会重复记一次（LobsterAI 2026-12-19 实况）。
                    streak = ledger.mark_claimed(data, acc["id"], on)
                    results.append(CheckinResult(
                        acc["id"], acc["name"], "ok",
                        f"{detail}；台账已有服务端当日明细，未重复入账；连签 {streak}"))
                    trace.note(f"{acc['name']} 已确认到账且台账已有同步镜像，未重复入账",
                               label=tag)
                    continue
                results.append(_grant_success(acc, data, on, detail,
                                              override=_parse_granted(detail),
                                              already=already))
                continue
            if acc.get("failure_is_error"):
                results.append(CheckinResult(
                    acc["id"], acc["name"], "failed",
                    f"网页与客户端兜底均失败：{detail}"))
            else:
                hint = (
                    f"{detail}。请在 {acc['name']} 里手动签到 {acc.get('daily_amount') or 0}，"
                    f"然后执行: credit record {acc['id']} claimed {acc.get('daily_amount') or 0}"
                )
                status = "failed" if "超时" in detail else "pending"
                results.append(CheckinResult(acc["id"], acc["name"], status, hint))
            continue

        if mode == "manual":
            hint = f"请打开 {acc['name']} 手动签到 {acc.get('daily_amount') or 0}，然后执行: credit record {acc['id']} claimed {acc.get('daily_amount') or 0}"
            results.append(CheckinResult(acc["id"], acc["name"], "pending", hint))
            continue

        results.append(CheckinResult(acc["id"], acc["name"], "skipped", f"claim_mode={mode}"))

    # UI 组收尾：把前台/光标还给主人开跑前的窗口（仍在操作则自动放弃）。
    if guard:
        trace.note(f"UI 收尾：前台保还 {guard.restore()}")

    # 签到结束后对账：配了 credits_command / status_command 的账户，
    # 用服务端真实余额校正台账（含今天这笔是否到账）。失败不影响签到退出码。
    #
    # 2026-11-05：本轮真领到货时，把领取时刻告诉对账通道（字面量与
    # trae_credits.CLAIM_AFTER_ENV 同值，这里不做 import 以免 checkin 依赖单家模块）。
    # Trae 的余额来自客户端扩展异步导出的 dump：09:30:19 领完，09:32:54 对账读到的
    # 还是领之前的那份（remaining 2950，真值 3050.37），reconcile 当场把刚记的 100
    # 冲回 2950。日粒度闸门看不出「当天内的旧快照」，所以额外要求 dump 晚于领取。
    if any(r.status == "ok" for r in results):
        os.environ["AGENT_CREDIT_CLAIM_AFTER"] = str(time.time())
    sync_results = sync(only=only, data=data, on=on)
    for s in sync_results:
        journal.flow("sync", on=on, id=s.get("account_id"), ok=bool(s.get("ok")),
                     deferred=bool(s.get("deferred")),
                     detail=str(s.get("detail") or "")[:200])
    sync_deferred = {s["account_id"] for s in sync_results if s.get("deferred")}
    for r in results:
        if r.account_id in sync_deferred:
            r.sync_deferred = True
            # 领取没问题、只是对账让位：状态标 pending，汇总里能看出这笔还没对齐，
            # 下一轮/下一次空闲续跑时会自动补上。
            if r.status in ("ok", "skipped"):
                r.status = "pending"
                r.detail = (r.detail + "；对账延后（客户端正在使用中），稍后自动补齐").lstrip("；")

    ledger.save(data)
    trace.note("台账已写回 " + str(ledger.LEDGER_PATH))
    _refresh_board(data, on)
    _write_last_results(results, on, only)
    journal.finish_checkin(on)
    return results, data


def _write_last_results(
    results: list[CheckinResult], on: date, only: str | None = None
) -> None:
    """落一份本轮结果快照（logs/checkin_last.json）。

    _daily_chain 靠它判断「本轮某个账户到底试过没有」：Qoder 领取失败后，
    链路以前仍会在 1 分钟内再跑一遍 -Usage，白等 90s（2026-10-30 00:06 实况）。
    写失败只记一行，绝不影响签到结果。

    2026-12-22：`--only` 局部跑（每小时重试 / 手动单账户）改为**合并**进当天快照——
    以前只写这一个账户，会把其他账户的 pending 记录冲掉，下一次重试就读不到它们了。
    当天快照已存在时只覆盖本轮跑到的账户，其余保持原样；跨天则重新开始。
    """
    if _env_flag(SYNC_SKIP_ENV) or _env_flag("AGENT_CREDIT_SKIP_EXTERNAL"):
        return
    merged: dict[str, Any] = {}
    try:
        from .paths import LOG_DIR

        path = LOG_DIR / "checkin_last.json"
        if only and path.exists():
            try:
                prev = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                prev = None
            if isinstance(prev, dict) and prev.get("date") == on.isoformat():
                accounts = prev.get("accounts")
                if isinstance(accounts, dict):
                    merged.update(accounts)
    except Exception:
        path = None
    payload = {
        "date": on.isoformat(),
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "only": only,
        "accounts": {
            **merged,
            **{
                r.account_id: {"status": r.status, "detail": r.detail,
                               "deferred": bool(r.deferred),
                               "sync_deferred": bool(r.sync_deferred)}
                for r in results
            },
        },
    }
    try:
        from .paths import LOG_DIR

        LOG_DIR.mkdir(parents=True, exist_ok=True)
        (LOG_DIR / "checkin_last.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    except Exception as exc:
        trace.note(f"签到结果快照写入失败：{exc}")
    # 每日档案 1-签到结果（result.json / result.md + 结果事件进流程流水）
    journal.write_result(on, results, only=only)


def _refresh_board(data: dict[str, Any], on: date) -> None:
    """签到后刷一份积分余额看板（签到 → 对账 → 看板，一条链走完）。

    看板是副产物：失败只记一行日志，绝不能把签到搞挂。
    开关与对账一致（测试里不该往真目录写产物）。
    """
    if _env_flag(SYNC_SKIP_ENV) or _env_flag("AGENT_CREDIT_SKIP_EXTERNAL"):
        return
    try:
        paths = board.write(board.build(data=data, on=on))
        trace.note(f"积分看板已刷新 {paths['markdown']}")
        journal.flow("board_refreshed", on=on, path=str(paths["markdown"]))
    except Exception as exc:  # 看板失败不牵连签到
        trace.note(f"看板刷新失败：{exc}")


def _ledger_mirrors_today(data: dict[str, Any], account_id: str, on: date) -> bool:
    """台账里是否已有服务端镜像的**当日**发放条目（source=sync）。

    用于「领取脚本判 already、但服务端明细早已对账进账本」的情形：这时只补
    连签标记，不再加一笔，避免同一笔到账被记两次。
    """
    return any(
        str(e.get("source")) == "sync" and e.get("granted_at") == on.isoformat()
        for e in ledger.state(data, account_id)["entries"]
    )


def _grant_success(acc: dict[str, Any], data: dict[str, Any], on: date, detail: str,
                   override: int | None = None, already: bool = False) -> CheckinResult:
    streak = ledger.mark_claimed(data, acc["id"], on)
    if override:
        # 服务端实发额（外部脚本 [granted] 上报）：一条 daily 记到底，
        # 不再叠加 catalog 的 streak bonus，否则会重复计。
        daily, bonus = override, 0
        detail = f"{detail}（实发 {override}）"
    else:
        daily, bonus = _grant_amounts(acc, streak)
    if already:
        # 另一台机器/上一次已经签过：这里只补台账与连签，不再点击领取。
        # 金额仍按服务端实发或 catalog 常额记一条，随后对账会用服务端真值校正。
        detail = f"{detail}；服务端已是今日已签（already），按已签到入账"
    if daily:
        ledger.grant(data, acc["id"], daily, "daily", on)
    if bonus:
        ledger.grant(data, acc["id"], bonus, "streak", on)
    return CheckinResult(
        acc["id"], acc["name"], "ok", f"{detail}；连签 {streak}", daily + bonus
    )


def _lookup_day_table(table: Any, streak: int) -> int | None:
    """按天整档表查值。yaml_lite 会把 key 读成字符串、pyyaml 读成 int，两边都试。"""
    if not isinstance(table, dict):
        return None
    for key in (streak, str(streak)):
        if key in table:
            return int(table[key])
    return None


def _grant_amounts(acc: dict[str, Any], streak: int) -> tuple[int, int]:
    daily = int(acc.get("daily_amount") or 0)
    info = acc.get("streak") or {}
    # 有按天整档表就直接用它，不再走「daily + bonus」两段式。
    # 起因：MiniMax 的 day1 基础额度是 800、其他天是 400，单个 daily_amount
    # 表达不了这种「同周期内基础额度自己会变」的情况，硬套会少算/多算 400。
    total = _lookup_day_table(info.get("daily_amount_by_day"), streak)
    if total is not None:
        return total, 0
    bonus_on = info.get("bonus_on") or []
    if streak not in bonus_on:
        return daily, 0
    mode = info.get("mode") or "extra"
    # 按天分档的加成（MiniMax：day1=400、day4/7=600），没有就退回单一 bonus_amount。
    bonus_amount = _lookup_day_table(info.get("bonus_amount_by_day"), streak)
    if bonus_amount is None:
        bonus_amount = int(info.get("bonus_amount") or 0)
    if mode == "set_daily":
        return daily + bonus_amount, 0
    return daily, bonus_amount


def record_claimed(
    key: str,
    amount: int,
    source: str = "daily",
    expires: str | None = None,
    data: dict[str, Any] | None = None,
    on: date | None = None,
) -> dict[str, Any]:
    on = on or ledger.today()
    data = data or ledger.load()
    acc = find_account(key)
    if amount <= 0:
        amount = int(acc.get("daily_amount") or 0)
    if amount <= 0:
        raise ValueError("amount required")
    already = ledger.claimed_on(data, acc["id"], on)
    streak = ledger.mark_claimed(data, acc["id"], on)
    expires_on = ledger.parse_date(expires) if expires else None
    bonus_entry = None
    if source == "daily" and not already and not expires:
        daily, bonus = _grant_amounts(acc, streak)
        if amount == int(acc.get("daily_amount") or 0):
            amount = daily
        entry = ledger.grant(data, acc["id"], amount, source, on, expires_on)
        if bonus:
            bonus_entry = ledger.grant(data, acc["id"], bonus, "streak", on)
    else:
        entry = ledger.grant(data, acc["id"], amount, source, on, expires_on)
    ledger.save(data)
    return {
        "account": acc,
        "streak": streak,
        "already_today": already,
        "entry": entry,
        "bonus_entry": bonus_entry,
        "remaining": ledger.remaining(data, acc["id"], on),
    }


def _zero_entries(data: dict[str, Any], account_id: str) -> None:
    """把账本旧条目的剩余全部置零（快照/对账重建前的标准动作）。"""
    for entry in ledger.state(data, account_id)["entries"]:
        entry["remaining"] = 0


def set_balance(
    key: str,
    amount: int,
    expires: str | None = None,
    data: dict[str, Any] | None = None,
    on: date | None = None,
) -> dict[str, Any]:
    """Replace current remaining with a UI snapshot. Does not mark check-in."""
    on = on or ledger.today()
    data = data or ledger.load()
    acc = find_account(key)
    if amount < 0:
        raise ValueError("amount must be >= 0")
    _zero_entries(data, acc["id"])
    entry = None
    if amount > 0:
        expires_on = ledger.parse_date(expires) if expires else None
        entry = ledger.grant(data, acc["id"], amount, "snapshot", on, expires_on)
    # UI 实读快照也是一次对账；更新最近对账时间，看板才不会还停在旧日期。
    data["accounts"][acc["id"]]["last_sync"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ledger.save(data)
    return {
        "account": acc,
        "entry": entry,
        "remaining": ledger.remaining(data, acc["id"], on),
    }


def _parse_sync_output(out: str) -> dict[str, Any]:
    """对账命令输出的 JSON：整体解析，失败则取最后一个非空行（容忍前置告警）。"""
    text = (out or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        pass
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line:
            continue
        try:
            return json.loads(line)
        except ValueError:
            continue
    raise ValueError("对账输出不是 JSON")


def _apply_sync_payload(
    acc: dict[str, Any],
    payload: dict[str, Any],
    data: dict[str, Any],
    on: date,
) -> dict[str, Any]:
    """把对账输出落进账本。三种 catalog 契约：

    credits_command: {"grants": [{"remain": N, "expires": "YYYY-MM-DD"}],
                     "total": N} → 逐条写入（ledger.sync_grants），保留每条过期时间
    credits_command: {"detail": [{"amount": N, "remaining": M,
                     "granted_at": ..., "expires_at": ...}]} → 服务端给了
                     原始发放额/剩余/状态时整体镜像（ledger.sync_detail）
    credits_command: {"total": N, "reconcile": "fifo"} → 服务端只给总量时用它
                     （ledger.reconcile_total）：拿真值校正总数，但**不抹掉**台账里
                     逐日领取的批次与各自过期时间
    status_command:  {"balance": N, "claimed_today": bool} → 总量快照（单条 snapshot 条目）
    """
    if not isinstance(payload, dict):
        raise ValueError("对账输出不是 JSON 对象")
    # 2026-12-29：小浣熊明细采集是骨架版（只认「每日积分发放」到账，消耗排版未校准），
    # 载荷显式标 sync_ready=false。这里硬拒绝，避免有人把它接进 credits_command 后
    # 用「猜出来的」发放/余额覆盖台账（历史上余额被清成 0 的坑已经踩过两次）。
    if payload.get("sync_ready") is False:
        raise ValueError("对账载荷标记 sync_ready=false（明细解析尚未校准），拒绝写入台账")
    if isinstance(payload.get("ui_detail"), dict):
        # 客户端积分明细载荷（小浣熊）：逐笔到账→entries、到账/消耗→credit_events。
        # 模块自己校验「构成桶之和 = 页面可用积分」，对不上就拒绝，这里只做分发。
        from . import xiaohuanxiong_credits  # 局部导入：只有带明细载荷的对账才需要 UI 模块
        result = xiaohuanxiong_credits.apply_payload(data, payload["ui_detail"], on)
        return {**result, "mode": "ui-detail"}
    # 账期口径随载荷落账：服务端的 expireTime 是账期边界，不等于每笔的到期日
    # （2026-11-10 Trae 实测：账期 11-30，但 27 笔签到积分实际在 11-12~12-11 间到期）。
    # 存下来供看板/排查区分「边界」与「真值」，不参与余额计算。
    for key in ("billing_cycle", "granularity"):
        if payload.get(key):
            ledger.state(data, acc["id"])[key] = payload[key]
    if isinstance(payload.get("detail"), list):
        result = ledger.sync_detail(data, acc["id"], payload["detail"], on)
        return {**result, "mode": "detail"}
    if isinstance(payload.get("grants"), list):
        # 2026-12-02 空载荷保护：credits_command 在登录态失效 / dump 抓到空白帧时会
        # 返回 total=0 + grants=[]——这是查询失败，不是「服务端真的余额为 0」。
        # sync_grants 会把旧条目 remaining 全部置零，空 grants 就直接清账（今早实锤：
        # Trae 余额从 2769 被清成 0，只能手动 set-balance 救回）。
        # 判据：grants 列表里没有任何 remain>0 的条目，且 total 缺失或 ≤0 → 视为失败。
        grants = payload["grants"]
        total = payload.get("total")
        valid = [g for g in grants
                 if isinstance(g, dict)
                 and isinstance(g.get("remain"), (int, float))
                 and not isinstance(g.get("remain"), bool)
                 and g["remain"] > 0]
        total_zero = (not isinstance(total, (int, float))
                      or isinstance(total, bool)
                      or total <= 0)
        if not valid and total_zero:
            before = ledger.remaining(data, acc["id"], on)
            raise ValueError(
                f"对账载荷为空（grants={len(grants)} 条有效 0、total={total}）——"
                f"疑似登录态失效或 dump 抓空帧，拒绝清账（当前账面 {before}）")
        result = ledger.sync_grants(data, acc["id"], grants, on)
        return {**result, "mode": "grants"}
    if payload.get("reconcile") and isinstance(payload.get("total"), (int, float)) \
            and not isinstance(payload.get("total"), bool):
        result = ledger.reconcile_total(data, acc["id"], int(round(payload["total"])), on)
        return {**result, "mode": "reconcile"}
    balance = payload.get("balance")
    if isinstance(balance, (int, float)) and not isinstance(balance, bool):
        # 2026-12-02 空载荷保护：status_command 在登录态失效时也会返回 balance=0
        # （把失败当真值）。balance=0 且当前账面有余额 → 拒绝清账。
        before = ledger.remaining(data, acc["id"], on)
        if balance <= 0 and before > 0:
            raise ValueError(
                f"对账载荷 balance={balance}（当前账面 {before}）——"
                f"疑似登录态失效，拒绝清账")
        _zero_entries(data, acc["id"])
        if balance > 0:
            ledger.grant(data, acc["id"], int(balance + 0.5), "snapshot", on)
        return {"before": before, "after": ledger.remaining(data, acc["id"], on),
                "entries": 1 if balance > 0 else 0, "mode": "snapshot"}
    raise ValueError("对账输出缺少 grants 或 balance 字段")


def _sync_command(acc: dict[str, Any], explicit: bool) -> str:
    """该账户本轮要不要对账，返回要跑的命令（空串 = 不对账）。

    catalog 标了 `sync_enabled: false` 的账户只在**显式** `credit.py sync --only`
    时跑：每日对账轮（checkin 末尾、定时 sync）跳过它。2026-12-29 给小浣熊明细
    采集用——解析口径还没拿真实明细校准完，先不接进默认路径。
    """
    command = (acc.get("credits_command") or "").strip() \
        or (acc.get("status_command") or "").strip()
    if command and acc.get("sync_enabled") is False and not explicit:
        return ""
    return command


def sync(
    only: str | None = None,
    data: dict[str, Any] | None = None,
    on: date | None = None,
) -> list[dict[str, Any]]:
    """对账：拉服务端真实余额校正台账（不记签到、不动连签状态）。

    能力来自 catalog：credits_command（逐条明细，优先）或 status_command（总量快照）；
    `sync_enabled: false` 的账户只在显式 `--only` 时才跑（见 _sync_command）。
    两个开关：AGENT_CREDIT_SKIP_SYNC=1 只关对账；AGENT_CREDIT_SKIP_EXTERNAL=1
    （测试用）连带关——对账命令同属 external，测试里不该真联网。
    单账户失败只记一条，不影响其他账户，更不改变 checkin 的退出码。
    """
    on = on or ledger.today()
    owns_data = data is None
    data = data if data is not None else ledger.load()
    results: list[dict[str, Any]] = []
    if _env_flag(SYNC_SKIP_ENV) or _env_flag("AGENT_CREDIT_SKIP_EXTERNAL"):
        trace.note("对账已跳过（AGENT_CREDIT_SKIP_SYNC / AGENT_CREDIT_SKIP_EXTERNAL）")
        return results
    targets = [find_account(only)] if only else accounts()
    for acc in targets:
        # 今日停用/时间窗外的账户连对账也跳过：credits_command 可能内部冷启动
        # 客户端（AutoClaw 就是），停用日不该有任何拉起动作。
        plan_reason = plan_mod.blocked_reason(acc["id"], on)
        if plan_reason and acc["id"] == "autoclaw":
            # 2026-12-22：AutoClaw 1.0 已下线停用，但 2.0 还能签。1.0 与 2.0 共用
            # 同一个台账 / 明细来源（autoclaw_credits_ui_capture2.py，采集 2.0 页），
            # 所以 autoclaw 停用（1.0）时，对账跟 autoclaw2 计划项走。
            if not plan_mod.blocked_reason("autoclaw2", on):
                plan_reason = None
        if plan_reason:
            trace.note(f"{acc['name']} 对账跳过：{plan_reason}", label=acc["id"])
            continue
        command = _sync_command(acc, explicit=only is not None)
        if not command:
            continue
        missing = _missing_requires(acc)
        if missing:
            trace.note(f"{acc['name']} 跳过对账：客户端依赖缺失（{missing}）",
                       label=acc["id"])
            continue
        command = command.replace("{REPO}", str(REPO_ROOT))
        # 对账命令的耗时差异很大（读日志 1s vs 冷启动 UI 采集 90s+），
        # 允许 catalog 用 sync_timeout 单独指定；默认仍是 60s。
        try:
            sync_timeout = int(acc.get("sync_timeout") or 60)
        except (TypeError, ValueError):
            sync_timeout = 60
        rc, out = trace.stream(command, shell=True, label=acc["id"], timeout=sync_timeout)
        item = {"account_id": acc["id"], "name": acc["name"]}
        if rc is None:
            results.append({**item, "ok": False, "detail": "对账命令超时"})
            continue
        if rc == SYNC_DEFERRED_EXIT:
            # 客户端正在使用中：不是失败，是本轮主动让位。记下尝试时刻与原因，
            # last_sync 保持上一次成功的时间，方便看板看出「几天没对上」。
            tail = out.strip().splitlines()
            last = tail[-1].removeprefix("[deferred] ").strip()[:200] if tail else ""
            detail = last or "客户端正在使用中，本轮跳过对账"
            state = ledger.state(data, acc["id"])
            state["last_sync_attempt"] = time.strftime("%Y-%m-%d %H:%M:%S")
            state["last_sync_skip"] = detail
            results.append({**item, "ok": False, "deferred": True, "detail": detail})
            trace.note(f"{acc['name']} 对账跳过：{detail}", label=acc["id"])
            continue
        if rc != 0:
            tail = out.strip().splitlines()
            last = tail[-1][:200] if tail else ""
            results.append({**item, "ok": False,
                            "detail": f"对账命令失败 exit={rc}" + (f" | {last}" if last else "")})
            continue
        try:
            payload = _parse_sync_output(out)
            applied = _apply_sync_payload(acc, payload, data, on)
        except ValueError as exc:
            results.append({**item, "ok": False, "detail": str(exc)})
            continue
        ledger.mark_synced(data, acc["id"])
        ledger.state(data, acc["id"]).pop("last_sync_skip", None)
        results.append({**item, "ok": True, **applied})
        trace.note(f"{acc['name']} 对账：{applied['before']} → {applied['after']} "
                   f"（{applied['mode']}，{applied['entries']} 条）", label=acc["id"])
    # 自己 load 的账本自己存；checkin 路径传入共用 data，由调用方统一保存
    if owns_data and results:
        ledger.save(data)
    return results


def record_used(key: str, amount: int, data: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data or ledger.load()
    acc = find_account(key)
    used = ledger.consume(data, acc["id"], amount)
    ledger.save(data)
    return {
        "account": acc,
        "used": used,
        "requested": amount,
        "remaining": ledger.remaining(data, acc["id"]),
    }


def due(data: dict[str, Any] | None = None, on: date | None = None) -> dict[str, Any]:
    on = on or ledger.today()
    data = data or ledger.load()
    must_claim = []
    pending_manual = []
    for acc in accounts():
        should, reason = _should_claim(acc, data, on)
        if not should:
            continue
        item = {"id": acc["id"], "name": acc["name"], "reason": reason, "mode": acc.get("claim_mode")}
        mode = acc.get("claim_mode")
        has_cmd = bool((acc.get("command") or "").strip())
        if mode == "ui" or (mode == "external" and has_cmd):
            must_claim.append(item)
        else:
            pending_manual.append(item)

    from .catalog import calendar_items

    cal = []
    for item in calendar_items():
        raw = str(item.get("date") or "")
        if raw == "monthly-01":
            if on.day == 1:
                cal.append(item)
            continue
        d = ledger.parse_date(raw)
        if d and 0 <= (d - on).days <= 14:
            cal.append({**item, "days_left": (d - on).days})

    return {
        "must_claim": must_claim,
        "pending_manual": pending_manual,
        "expiring": ledger.expiring_within(data, 7, on),
        "calendar": cal,
    }
