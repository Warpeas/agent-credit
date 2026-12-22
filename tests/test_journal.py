# -*- coding: utf-8 -*-
"""每日分级档案（agent_credit/journal.py）回归测试（2026-12-22）。

只测落盘结构：不碰签到流程/网络/GUI。四层目录各写什么、字段全不全。
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from agent_credit import journal, plan


def _fake_results():
    return [
        SimpleNamespace(account_id="workbuddy", name="WorkBuddy", status="skipped",
                        amount=0, detail="今日已签", deferred=False, sync_deferred=False),
        SimpleNamespace(account_id="trae", name="Trae", status="ok", amount=100,
                        detail="签到成功", deferred=False, sync_deferred=False),
        SimpleNamespace(account_id="minimax", name="MiniMax Code", status="pending",
                        amount=0, detail="未确认到账", deferred=False, sync_deferred=False),
    ]


def _use_tmp(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "DAILY_ROOT", tmp_path / "daily")
    monkeypatch.setattr(journal, "LOG_DIR", tmp_path)


def test_result_and_flow_files(tmp_path, monkeypatch) -> None:
    _use_tmp(tmp_path, monkeypatch)
    results = _fake_results()
    journal.write_result("2026-12-22", results, only=None)

    day = tmp_path / "daily" / "2026-12-22"
    payload = json.loads((day / journal.RESULT_DIR / "result.json").read_text(encoding="utf-8"))
    assert payload["date"] == "2026-12-22"
    assert payload["accounts"]["trae"]["status"] == "ok"
    assert payload["accounts"]["trae"]["amount"] == 100
    assert payload["accounts"]["minimax"]["status"] == "pending"

    md = (day / journal.RESULT_DIR / "result.md").read_text(encoding="utf-8")
    assert "签到结果 · 2026-12-22" in md
    assert "汇总：ok 1 / pending 1 / skipped 1" in md
    assert "| Trae |" in md

    lines = [json.loads(x) for x in
             (day / journal.FLOW_DIR / "flow.jsonl").read_text(encoding="utf-8").splitlines()]
    events = [x["event"] for x in lines]
    assert events.count("account_result") == 3
    flow_md = (day / journal.FLOW_DIR / "flow.md").read_text(encoding="utf-8")
    assert "account_result" in flow_md


def test_partial_run_does_not_overwrite_full_result(tmp_path, monkeypatch) -> None:
    """checkin --only 的局部结果另写 result-part-<id>，不覆盖当天全量 result。"""
    _use_tmp(tmp_path, monkeypatch)
    journal.write_result("2026-12-22", _fake_results(), only=None)
    full_before = (tmp_path / "daily" / "2026-12-22" / journal.RESULT_DIR / "result.json").read_text(encoding="utf-8")
    one = [SimpleNamespace(account_id="minimax", name="MiniMax Code", status="pending",
                           amount=0, detail="未确认到账", deferred=False, sync_deferred=False)]
    journal.write_result("2026-12-22", one, only="minimax")
    day = tmp_path / "daily" / "2026-12-22" / journal.RESULT_DIR
    assert (day / "result.json").read_text(encoding="utf-8") == full_before
    part = json.loads((day / "result-part-minimax.json").read_text(encoding="utf-8"))
    assert list(part["accounts"]) == ["minimax"]
    assert (day / "result-part-minimax.md").exists()


def test_ledger_snapshot_and_delta(tmp_path, monkeypatch) -> None:
    _use_tmp(tmp_path, monkeypatch)
    data = {
        "version": 1,
        "updated_at": "2026-12-22T16:00:00",
        "accounts": {
            "trae": {"streak_current": 2, "last_claim_date": "2026-12-22", "entries": [
                {"id": "trae-2026-12-22-daily", "amount": 100, "remaining": 100,
                 "granted_at": "2026-12-22", "expires_at": "2027-01-21", "source": "daily"},
                {"id": "trae-2026-12-01-daily", "amount": 100, "remaining": 0,
                 "granted_at": "2026-12-01", "expires_at": "2026-12-31", "source": "daily"},
            ]},
        },
        "dispatches": [],
    }
    journal.keep_ledger(data, on="2026-12-22")
    day = tmp_path / "daily" / "2026-12-22" / journal.LEDGER_DIR
    snap = json.loads((day / "ledger.json").read_text(encoding="utf-8"))
    assert snap["accounts"]["trae"]["streak_current"] == 2
    delta = json.loads((day / "ledger-delta.json").read_text(encoding="utf-8"))
    assert delta["date"] == "2026-12-22"
    assert [e["id"] for e in delta["entries_today"]] == ["trae-2026-12-22-daily"]
    assert delta["remaining"]["trae"] == 100


def test_archive_log_copies_checkin_log(tmp_path, monkeypatch) -> None:
    _use_tmp(tmp_path, monkeypatch)
    (tmp_path / "checkin_2026-12-22.log").write_text("hello\n", encoding="utf-8")
    journal.archive_log("2026-12-22")
    copied = tmp_path / "daily" / "2026-12-22" / journal.RAW_DIR / "checkin.log"
    assert copied.read_text(encoding="utf-8") == "hello\n"


def test_plan_extra_item_has_name(tmp_path, monkeypatch) -> None:
    """catalog 之外的链路计划项（autoclaw2）要能显示自定义 name。"""
    plan_file = tmp_path / "plan.yaml"
    plan_file.write_text(
        "accounts:\n"
        "  - id: autoclaw\n    enabled: false\n    reason: 1.0 已下线\n"
        "  - id: autoclaw2\n    name: AutoClaw 2.0 自动领取\n    enabled: true\n",
        encoding="utf-8")
    monkeypatch.setattr(plan, "PLAN_PATH", plan_file)
    snap = plan.snapshot()
    rows = {r["id"]: r for r in snap["accounts"]}
    assert rows["autoclaw"]["state"] == "disabled"
    assert rows["autoclaw2"]["name"] == "AutoClaw 2.0 自动领取"
    assert rows["autoclaw2"]["state"] == "enabled"