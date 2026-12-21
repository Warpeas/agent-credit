"""点击方式：每种方式一个独立策略 + 一个按顺序尝试的调度器。

为什么拆开（经验，实测细节见 doc/click-strategies.md）：
- 小浣熊的 aliyunCaptcha 检的是**输入来源**。Playwright/CDP 的 page.click、DOM
  click、UIA InvokePattern 都会被判成自动化并弹滑块；可见窗口 + SendInput 能过
  （2026-12-21 网页端 8888→9188 实测，全程无滑块）。
- 所以默认顺序是 sendinput → mouse_event → uia-invoke → cdp：前两个是内核级真实
  输入（过风控），第三个不动鼠标也不用前台（但属于程序化触发），最后才是脚本层
  派发（最容易被识别、还要 --enable-automation）。
- 签到流程**不**走调度器：仍只用 sendinput（行为不变）。这里是给其它项目复用的，
  需要「这个控件点不动就换一种试试」时直接用 ClickDispatcher。

用法：
    from agent_credit.click_strategies import ClickTarget, ClickDispatcher

    target = ClickTarget(process="Xiaohuanxiong", title="小浣熊", name=r"^领取$")
    result = ClickDispatcher().click(target)
    if not result.ok:
        print(result.detail, result.attempts)
"""
from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from . import visible_input

# 默认尝试顺序：真实输入优先，越往后越「程序化」
DEFAULT_ORDER = ("sendinput", "mouse_event", "uia-invoke", "cdp")


@dataclass
class ClickTarget:
    """一次点击的目标。本地窗口类策略用 name/process/title，CDP 策略用 page/selector。"""

    name: str = ""                    # UIA 控件名正则（找到才点）
    process: str = ""                 # 窗口所属进程名正则（可空，但不建议和 title 同时空）
    title: str = ""                   # 窗口标题正则
    expect: str = ""                  # 点完等正文出现这个正则（可选）
    wait: int = 30                    # 等窗口/控件的秒数
    expect_seconds: int = 20          # 等反馈的秒数
    label: str = "click"              # 结果文件名标签
    selector: str = ""                # CDP 用的 CSS 选择器
    page: Any = None                  # Playwright Page 对象（CDP 策略用）

    def visible_ready(self) -> bool:
        """本地窗口类策略能不能用这个目标（至少要能唯一定位一个窗口）。"""
        return bool(self.name) and bool(self.process or self.title)


@dataclass
class Attempt:
    method: str
    ok: bool
    detail: str


@dataclass
class ClickResult:
    ok: bool
    method: str
    detail: str
    attempts: list[Attempt] = field(default_factory=list)

    def summary(self) -> str:
        """一行摘要，适合写日志：sendinput=fail(mouse_event=ok) 这种。"""
        parts = [f"{a.method}={'ok' if a.ok else 'fail'}" for a in self.attempts]
        return f"{self.method or '-'}: " + ", ".join(parts)


class Strategy:
    """一种点击方式。子类只需实现 name / click()，依赖检查可覆写 available()。"""

    name = ""

    def available(self) -> bool:
        return True

    def click(self, target: ClickTarget) -> tuple[bool, str]:  # pragma: no cover - 抽象
        raise NotImplementedError

    def __repr__(self) -> str:  # pragma: no cover - 调试用
        return f"<{type(self).__name__} {self.name}>"


class _VisibleCliStrategy(Strategy):
    """走共享输入层（scripts/visible_click.ps1）的策略基类：UIA 定位 + 指定点击方式。"""

    method = ""

    def click(self, target: ClickTarget) -> tuple[bool, str]:
        if not target.visible_ready():
            return False, "目标没有 UIA 控件名或窗口标识，跳过"
        payload = visible_input.run(
            "click",
            process=target.process,
            title=target.title,
            name=target.name,
            expect=target.expect,
            wait=target.wait,
            expect_seconds=target.expect_seconds,
            label=target.label,
            method=self.method,
        )
        status = str(payload.get("status") or "")
        detail = str(payload.get("detail") or status)
        return status == "ok", detail


class SendInputStrategy(_VisibleCliStrategy):
    """可见窗口 + SendInput（真实输入队列 + 拟人轨迹）。过 aliyunCaptcha 的是这条。"""

    name = "sendinput"
    method = "sendinput"


class MouseEventStrategy(_VisibleCliStrategy):
    """老 API mouse_event 兜底：同为内核级注入，但可能被钩子/驱动过滤。"""

    name = "mouse_event"
    method = "mouse_event"


class UiaInvokeStrategy(_VisibleCliStrategy):
    """UIA InvokePattern 直接触发：不动鼠标、不用前台，但风控视为程序化触发。"""

    name = "uia-invoke"
    method = "uia-invoke"


class CdpStrategy(Strategy):
    """Playwright/CDP 的 page.click：最省事，但需要自动化开关，最容易被验证码识别。

    只借用调用方已经打开的 page（本仓库签到刻意不用它起浏览器）。
    """

    name = "cdp"

    def available(self) -> bool:
        return importlib.util.find_spec("playwright") is not None

    def click(self, target: ClickTarget) -> tuple[bool, str]:
        if target.page is None:
            return False, "没有传入 Playwright page，跳过"
        if not target.selector:
            return False, "没有 CSS 选择器，跳过"
        try:
            target.page.click(target.selector, timeout=15000)
        except Exception as exc:  # noqa: BLE001 - Playwright 的异常类型随版本变
            return False, f"CDP 点击失败：{exc}"
        return True, f"CDP 已点击 {target.selector}"


def default_strategies() -> list[Strategy]:
    return [SendInputStrategy(), MouseEventStrategy(), UiaInvokeStrategy(), CdpStrategy()]


class ClickDispatcher:
    """按顺序尝试多种点击方式，第一个成功就停；每次都留下 attempt 记录。"""

    def __init__(
        self,
        strategies: Iterable[Strategy] | None = None,
        order: Sequence[str] | None = None,
    ) -> None:
        pool = list(strategies) if strategies is not None else default_strategies()
        self._pool = {s.name: s for s in pool}
        if order is None:
            # 只按默认顺序排**已注册**的：自定义策略集不该因为默认顺序里缺项而刷噪音
            order = [n for n in DEFAULT_ORDER if n in self._pool]
            order += [n for n in self._pool if n not in DEFAULT_ORDER]
        self.order = tuple(order)

    @property
    def strategies(self) -> dict[str, Strategy]:
        return dict(self._pool)

    def click(
        self,
        target: ClickTarget,
        *,
        order: Sequence[str] | None = None,
    ) -> ClickResult:
        attempts: list[Attempt] = []
        for name in (order or self.order):
            strat = self._pool.get(name)
            if strat is None:
                attempts.append(Attempt(name, False, "没有注册这个策略"))
                continue
            if not strat.available():
                attempts.append(Attempt(name, False, "依赖不可用，跳过"))
                continue
            ok, detail = strat.click(target)
            attempts.append(Attempt(name, ok, detail))
            if ok:
                return ClickResult(True, name, detail, attempts)
        last = attempts[-1].detail if attempts else "没有可用的点击方式"
        return ClickResult(False, "", last, attempts)


def click(target: ClickTarget, *, order: Sequence[str] | None = None) -> ClickResult:
    """一次性入口：用默认调度器点一次目标。"""
    return ClickDispatcher().click(target, order=order)
