#!/usr/bin/env python3
"""Deployment layer tests — offline healthcheck (Phase C tail) and the §13.3
critical alert on botctl halt."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import core.kill_switch as ks  # noqa: E402
import deploy.healthcheck as hc  # noqa: E402
from deploy.healthcheck import run_checks  # noqa: E402


@pytest.fixture(autouse=True)
def _tmp_health_state(tmp_path, monkeypatch):
    monkeypatch.setattr(hc, "DATA_DIR", tmp_path / "spread-convergence")
    monkeypatch.setattr(ks, "KILL_SWITCH_PATH", tmp_path / "killswitch.json")
    monkeypatch.setattr(ks, "HISTORY_PATH", tmp_path / "killswitch.history.jsonl")
    monkeypatch.setattr("core.risk_engine.BREAKER_STATE_PATH",
                        tmp_path / "risk_state.json")
    monkeypatch.setattr("core.persistence._db_file", tmp_path / "state.db")
    monkeypatch.setattr("execution.intent_journal._journal_file",
                        tmp_path / "intents.jsonl")
    yield


def _write_journal(rows: list[dict[str, Any]], tmp_path) -> None:
    d = tmp_path / "spread-convergence"
    d.mkdir(parents=True, exist_ok=True)
    with (d / "journal.jsonl").open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def _ts(offset_sec: float) -> str:
    from datetime import datetime, timedelta, timezone

    tz8 = timezone(timedelta(hours=8))
    return datetime.fromtimestamp(time.time() + offset_sec, tz=tz8).strftime(
        "%Y-%m-%d %H:%M:%S")


def test_healthcheck_healthy_fresh_journal(tmp_path) -> None:
    _write_journal([{"ts": _ts(-5)}], tmp_path)  # 5s ago in the journal's UTC+8 stamp
    report = run_checks(now=time.time())
    assert report["verdict"] == "HEALTHY", report
    assert report["checks"]["journal_fresh"]["ok"] is True
    assert report["checks"]["ledger_unresolved"]["ok"] is True
    assert report["checks"]["intents"]["ok"] is True


def test_healthcheck_stale_journal_unhealthy(tmp_path) -> None:
    _write_journal([{"ts": _ts(-600)}], tmp_path)  # 10min old
    report = run_checks(now=time.time())
    assert report["verdict"] == "UNHEALTHY"
    detail = report["checks"]["journal_fresh"]["detail"]
    assert detail.startswith("last cycle ") and "ago (limit 90s)" in detail
    assert report["checks"]["journal_fresh"]["ok"] is False


def test_healthcheck_missing_journal_unhealthy(tmp_path) -> None:
    report = run_checks(now=time.time())
    assert report["verdict"] == "UNHEALTHY"
    assert "never ran" in report["checks"]["journal_fresh"]["detail"]


def test_healthcheck_degraded_on_unreadable(tmp_path, monkeypatch) -> None:
    _write_journal([{"ts": _ts(-5)}], tmp_path)
    # break the ledger read (loader raises something unexpected)
    monkeypatch.setattr(
        "execution.pure_futures_executor.load_pure_futures_positions",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk gone")),
    )
    report = run_checks(now=time.time())
    assert report["verdict"] == "DEGRADED"
    assert report["checks"]["ledger_unresolved"]["ok"] is None


def test_healthcheck_kill_switch_active_is_visible_not_failed(tmp_path) -> None:
    _write_journal([{"ts": _ts(-5)}], tmp_path)
    ks.halt("maintenance window", by="alice")
    report = run_checks(now=time.time())
    assert report["verdict"] == "HEALTHY"
    assert "ACTIVE" in report["checks"]["kill_switch"]["detail"]
    assert "maintenance" in report["checks"]["kill_switch"]["detail"]


def test_halt_sends_critical_alert(tmp_path, monkeypatch) -> None:
    from cli import botctl

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "core.notify.send_notification",
        lambda title, body, cfg=None, **kw: sent.append((title, body)) or True,
    )
    args = argparse.Namespace(reason="weekend risk off", by="alice", config=None)
    rc = botctl.cmd_halt(args)
    assert rc == 0
    assert sent and sent[0][0] == "KILL SWITCH ACTIVE"
    assert "weekend risk off" in sent[0][1]
    assert ks.is_halted() is not None and "weekend risk off" in str(ks.is_halted())


def test_unhealthy_verdict_pushes_notification(tmp_path, monkeypatch, capsys) -> None:
    # stale journal → UNHEALTHY → §13.3 notification with stable message
    _write_journal([{"ts": _ts(-600)}], tmp_path)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "core.notify.send_notification",
        lambda title, body, cfg=None, **kw: sent.append((title, body)) or True,
    )
    # run main() with argv as the systemd timer would
    monkeypatch.setattr("sys.argv", ["healthcheck.py"])
    rc = hc.main()
    assert rc == 1
    assert sent and sent[0][0] == "Bot healthcheck UNHEALTHY"
    assert "journal_fresh" in sent[0][1]


def test_unhealthy_no_notify_flag_suppresses_notification(tmp_path, monkeypatch) -> None:
    _write_journal([{"ts": _ts(-600)}], tmp_path)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "core.notify.send_notification",
        lambda title, body, cfg=None, **kw: sent.append((title, body)) or True,
    )
    monkeypatch.setattr("sys.argv", ["healthcheck.py", "--no-notify"])
    rc = hc.main()
    assert rc == 1
    assert sent == []


def test_healthy_verdict_does_not_notify(tmp_path, monkeypatch) -> None:
    _write_journal([{"ts": _ts(-5)}], tmp_path)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "core.notify.send_notification",
        lambda title, body, cfg=None, **kw: sent.append((title, body)) or True,
    )
    monkeypatch.setattr("sys.argv", ["healthcheck.py"])
    rc = hc.main()
    assert rc == 0
    assert sent == []
