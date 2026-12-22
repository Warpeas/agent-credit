# -*- coding: utf-8 -*-
"""checkin_last.json 在 --only 局部跑时的合并语义（2026-12-22）。

旧行为：`credit.py checkin --only <id>` 只写这一个账户的 results，
会把其他账户的 pending/deferred 记录冲掉——下一小时重试读到的快照里只剩它，
其他待重试账户就被漏掉。现在只覆盖本轮跑到的账户，其余保留（同一天内）。
"""
from __future__ import annotations

import json
from datetime import date

from agent_credit import checkin, journal, paths


class _R:
    def __init__(self, account_id, status, detail="", deferred=False, sync_deferred=False):
        self.account_id = account_id
        self.name = account_id
        self.status = status
        self.detail = detail
        self.amount = 0
        self.deferred = deferred
        self.sync_deferred = sync_deferred


def _run(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "LOG_DIR", tmp_path)
    monkeypatch.setattr(journal, "DAILY_ROOT", tmp_path / "daily")
    monkeypatch.setattr(journal, "LOG_DIR", tmp_path)
    monkeypatch.delenv(checkin.SYNC_SKIP_ENV, raising=False)
    monkeypatch.delenv("AGENT_CREDIT_SKIP_EXTERNAL", raising=False)
    return tmp_path / "checkin_last.json"


def test_only_merges_into_today_snapshot(tmp_path, monkeypatch) -> None:
    last = _run(tmp_path, monkeypatch)
    on = date(2026, 12, 22)
    # 全量快照：minimax pending，trae ok
    checkin._write_last_results(
        [_R("minimax", "pending", "未确认到账"), _R("trae", "ok")], on, None)
    snap = json.loads(last.read_text(encoding="utf-8"))
    assert set(snap["accounts"]) == {"minimax", "trae"}

    # 局部跑 trae（每小时重试/手动）——minimax 的记录不能被冲掉
    checkin._write_last_results([_R("trae", "ok")], on, only="trae")
    snap = json.loads(last.read_text(encoding="utf-8"))
    assert set(snap["accounts"]) == {"minimax", "trae"}
    assert snap["accounts"]["minimax"]["status"] == "pending"
    assert snap["only"] == "trae"


def test_only_new_day_starts_fresh(tmp_path, monkeypatch) -> None:
    last = _run(tmp_path, monkeypatch)
    checkin._write_last_results([_R("minimax", "pending")], date(2026, 12, 22), None)
    checkin._write_last_results([_R("trae", "ok")], date(2026, 12, 23), only="trae")
    snap = json.loads(last.read_text(encoding="utf-8"))
    assert snap["date"] == "2026-12-23"
    assert set(snap["accounts"]) == {"trae"}