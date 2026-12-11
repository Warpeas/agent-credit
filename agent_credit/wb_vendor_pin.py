"""WorkBuddy vendored 签到脚本的版本指纹与上游更新检查（方向 A：轻量）。

背景：WorkBuddy 签到走的是社区脚本 vendor/workbuddy-auto-signin/signin.py
（见 catalog.yaml 的 workbuddy.command）。客户端 5.12.1 改安装布局后，旧版
脚本报 HELPER_PROTOCOL，但因为是静态 vendored 拷贝、没有版本感知，我们无从
知道「该更新了」，只能靠人去翻社区（2026-12-11 实况）。

本模块不改变「手动升级」的定位，只消除「盲」：
  * data/wb_vendor_pin.json 记录当前 vendored 的 signin.py 对应上游哪个
    commit/tag（用 `credit wb-pin` 在升级后写入）。
  * `credit wb-check-update` 拉上游 main 最新 commit + 最新 release tag，
    与 pin 比对，报告是否落后、落后几个提交。

设计约束：
  * 只依赖标准库（urllib），不引入新包。
  * 只读上游元信息，绝不自动改写 vendor 里的脚本——升级是显式手动动作。
  * 网络/解析失败一律降级为可读提示，不抛栈、不影响签到主链路。
"""
from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .paths import ROOT as REPO_ROOT

UPSTREAM_REPO = "88lin/workbuddy-auto-signin"
VENDORED_REL = Path("vendor") / "workbuddy-auto-signin" / "signin.py"
UPSTREAM_PATH = "signin.py"
PIN_REL = Path("data") / "wb_vendor_pin.json"
_API = "https://api.github.com/repos/{repo}"
_TIMEOUT = 15.0


# ---------------------------------------------------------------- pin 读写

def pin_path() -> Path:
    return REPO_ROOT / PIN_REL


def vendored_path() -> Path:
    return REPO_ROOT / VENDORED_REL


def load_pin() -> dict[str, Any]:
    """读版本指纹；没有就返回带 pinned=False 的空记录。"""
    path = pin_path()
    if not path.is_file():
        return {"pinned": False, "repo": UPSTREAM_REPO, "file": str(VENDORED_REL)}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {"pinned": False, "repo": UPSTREAM_REPO,
                "file": str(VENDORED_REL), "error": "指纹文件损坏，请重跑 wb-pin"}
    data.setdefault("pinned", True)
    data.setdefault("repo", UPSTREAM_REPO)
    return data


def save_pin(sha: str, tag: str | None, note: str | None = None) -> dict[str, Any]:
    """写入/更新版本指纹（升级后由 wb-pin 调用）。"""
    record = {
        "pinned": True,
        "repo": UPSTREAM_REPO,
        "file": str(VENDORED_REL),
        "sha": sha,
        "tag": tag,
        "note": note,
        "vendored_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    path = pin_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return record


# ---------------------------------------------------------------- 本地指纹

def local_git_sha() -> str | None:
    """vendored 文件在「本仓库 git」里的 blob sha（不是上游 commit）。

    用途：仅用于判断升级后 vendor 文件本身是否已提交，避免「升级了但没
    纳入版本管理」。取不到（非 git / 文件未跟踪）返回 None，不阻塞。
    """
    rel = VENDORED_REL.as_posix()
    try:
        out = subprocess.run(
            ["git", "rev-parse", f"HEAD:{rel}"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=10,
        )
        if out.returncode == 0:
            return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def local_file_present() -> bool:
    return vendored_path().is_file()


# ---------------------------------------------------------------- 上游查询

def _get_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "agent-credit-wb-pin",
    })
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_head_commit(repo: str = UPSTREAM_REPO) -> dict[str, Any] | None:
    """上游默认分支里 vendored 文件的最新 commit（含 sha / date / message）。"""
    url = ("https://api.github.com/repos/{repo}/commits?path={path}&per_page=1"
           .format(repo=repo, path=UPSTREAM_PATH))
    data = _get_json(url)
    if not isinstance(data, list) or not data:
        return None
    c = data[0]
    return {
        "sha": c.get("sha", ""),
        "date": (c.get("commit") or {}).get("committer", {}).get("date", ""),
        "message": ((c.get("commit") or {}).get("message") or "").splitlines()[0]
        if (c.get("commit") or {}).get("message") else "",
        "html_url": c.get("html_url", ""),
    }


def fetch_commit_at(ref: str, repo: str = UPSTREAM_REPO) -> dict[str, Any] | None:
    """上游某个 tag/分支/commit 上 vendored 文件所在的 commit。"""
    url = ("https://api.github.com/repos/{repo}/commits?sha={ref}&path={path}&per_page=1"
           .format(repo=repo, ref=ref, path=UPSTREAM_PATH))
    data = _get_json(url)
    if not isinstance(data, list) or not data:
        return None
    c = data[0]
    return {
        "sha": c.get("sha", ""),
        "date": (c.get("commit") or {}).get("committer", {}).get("date", ""),
        "message": ((c.get("commit") or {}).get("message") or "").splitlines()[0]
        if (c.get("commit") or {}).get("message") else "",
    }


def fetch_latest_release(repo: str = UPSTREAM_REPO) -> dict[str, Any] | None:
    """上游最新 release 的 tag / 发布时间 / 说明链接。"""
    data = _get_json(_API.format(repo=repo) + "/releases/latest")
    if not isinstance(data, dict) or data.get("tag_name") is None:
        return None
    return {
        "tag": data.get("tag_name", ""),
        "published_at": data.get("published_at", ""),
        "html_url": data.get("html_url", ""),
        "name": data.get("name", ""),
    }


def count_commits_behind(base_sha: str, head_ref: str = "main",
                         repo: str = UPSTREAM_REPO) -> int | None:
    """pin 的 commit 落后上游 head_ref 几个提交（只统计 vendored 文件的变更）。"""
    url = ("https://api.github.com/repos/{repo}/compare/{base}...{head}"
           .format(repo=repo, base=base_sha, head=head_ref))
    try:
        data = _get_json(url)
    except urllib.error.HTTPError:
        return None
    if not isinstance(data, dict):
        return None
    return int(data.get("total_commits", 0) or 0)


# ---------------------------------------------------------------- 汇总报告

def check_update() -> dict[str, Any]:
    """比对 pin 与上游，产出一份可打印的报告字典。"""
    pin = load_pin()
    report: dict[str, Any] = {
        "repo": UPSTREAM_REPO,
        "vendored_file": str(VENDORED_REL),
        "vendored_present": local_file_present(),
        "pinned": bool(pin.get("pinned")),
        "errors": [],
    }
    if pin.get("pinned"):
        report["pinned_sha"] = pin.get("sha")
        report["pinned_tag"] = pin.get("tag")
        report["vendored_at"] = pin.get("vendored_at")
    report["local_git_blob_sha"] = local_git_sha()

    try:
        head = fetch_head_commit()
        if head:
            report["upstream_head"] = head
        else:
            report["errors"].append("上游未取到 signin.py 的提交记录")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        report["errors"].append(f"取上游 main 失败：{exc}")

    try:
        rel = fetch_latest_release()
        if rel:
            report["upstream_release"] = rel
    except urllib.error.HTTPError as exc:
        # 没有 release 也算正常，记一条不当作硬错误
        report["upstream_release"] = None
        report["errors"].append(f"取最新 release 失败：{exc.code}")
    except (urllib.error.URLError, OSError, ValueError) as exc:
        report["upstream_release"] = None
        report["errors"].append(f"取最新 release 失败：{exc}")

    # 落后判定：只有 pin 了 sha 且取到 head 才比
    behind = None
    if pin.get("pinned") and isinstance(report.get("upstream_head"), dict):
        head_sha = report["upstream_head"]["sha"]
        if head_sha and head_sha != pin.get("sha"):
            behind = count_commits_behind(pin["sha"])
            report["behind_commits"] = behind
            report["update_available"] = True
        else:
            report["update_available"] = False
            report["behind_commits"] = 0
    elif not pin.get("pinned"):
        report["update_available"] = None  # 未知：还没 pin
    report["compare_url"] = (
        "https://github.com/{repo}/compare/{base}...main".format(
            repo=UPSTREAM_REPO, base=(pin.get("sha") or "main")[:12])
        if pin.get("pinned") else
        "https://github.com/{repo}".format(repo=UPSTREAM_REPO)
    )
    return report


def format_report(r: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append(f"WorkBuddy vendored 脚本更新检查 — {r['repo']}")
    lines.append(f"  本地文件：{r['vendored_file']}  "
                 f"{'存在' if r['vendored_present'] else '缺失！'}")
    if r.get("pinned"):
        lines.append(f"  当前 pin：{str(r.get('pinned_sha'))[:12]}"
                     + (f"（tag {r['pinned_tag']}）" if r.get("pinned_tag") else ""))
        if r.get("vendored_at"):
            lines.append(f"  记录时间：{r['vendored_at']}")
    else:
        lines.append("  当前 pin：未记录（先跑 `credit wb-pin` 登记当前版本）")
    head = r.get("upstream_head")
    if isinstance(head, dict):
        lines.append(f"  上游 main：{head['sha'][:12]}  {head.get('date', '')}")
        if head.get("message"):
            lines.append(f"    └ {head['message']}")
    rel = r.get("upstream_release")
    if isinstance(rel, dict):
        lines.append(f"  最新 release：{rel['tag']}  {rel.get('published_at', '')}")

    if r.get("update_available") is True:
        lines.append("")
        lines.append(f"  ⬆️ 有更新：落后约 {r.get('behind_commits', '?')} 个提交"
                     f"（仅统计 signin.py 的变更）")
        lines.append(f"  对比：{r.get('compare_url')}")
        lines.append("  升级仍为手动：更新 vendor/workbuddy-auto-signin/signin.py 后"
                     "重跑 `credit wb-pin` 登记新版本。")
    elif r.get("update_available") is False:
        lines.append("")
        lines.append("  ✅ 已是上游最新（signin.py 无变更）")
    elif r.get("update_available") is None and r.get("pinned") is False:
        lines.append("")
        lines.append("  ❓ 无法判断是否落后：尚未 pin 当前版本。")
        lines.append(f"  上游地址：{r.get('compare_url')}")
    for err in r.get("errors", []):
        lines.append(f"  ⚠️ {err}")
    return "\n".join(lines)