#!/usr/bin/env python3
"""botctl doctor — operator preflight.

Cases:
  - clean host → exit 0, [OK] lines, and credential VALUES never surface
    in the output (only names/presence);
  - unreadable --config → FAIL, exit 1;
  - missing credentials → WARN (not FAIL): the bot can still run demo.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from cli.botctl import cmd_doctor  # noqa: E402


def _args(**over: Any) -> argparse.Namespace:
    d = {"config": None, "net": False, "telegram_test": False}
    d.update(over)
    return argparse.Namespace(**d)


def _ok_healthcheck(monkeypatch) -> None:
    monkeypatch.setattr(
        "deploy.healthcheck.run_checks",
        lambda cfg=None, now=None: {
            "verdict": "HEALTHY",
            "checks": {
                "journal_fresh": {"ok": True, "detail": "age=10s"},
                "kill_switch": {"ok": True, "detail": "inactive"},
                "ledger_unresolved": {"ok": True, "detail": "clean"},
                "intents": {"ok": True, "detail": "pending=0 adverse=0"},
                "sqlite_mirror": {"ok": True, "detail": "ok"},
            },
        },
    )


def _no_systemctl(monkeypatch) -> None:
    def _raise(*a, **kw):
        raise FileNotFoundError("systemctl")

    monkeypatch.setattr(subprocess, "run", _raise)


_CLEAN_CFG = {
    "telegram_bot_token": "12345:TELEGRAMSECRET",
    "telegram_chat_id": "42",
    "spreadConvergence": {
        "pollIntervalSec": 10,
        "makerEntryVenues": ["aster"],
        "makerTimeoutSec": 15,
        "makerOffsetBps": 10,
    },
}


def test_doctor_clean_ok_and_no_secret_leak(monkeypatch, capsys):
    _ok_healthcheck(monkeypatch)
    _no_systemctl(monkeypatch)
    import cli.botctl as bc

    monkeypatch.setattr(bc, "_load_cfg", lambda p: dict(_CLEAN_CFG))
    from cli.botctl import _DOCTOR_VENUE_ENV

    for vid, key_env, sec_env in _DOCTOR_VENUE_ENV:
        monkeypatch.setenv(key_env, f"{vid}KeyValue777")
        monkeypatch.setenv(sec_env, f"{vid}SecretValue888")
    rc = cmd_doctor(_args(config=None))
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "FAIL" not in out
    assert "OK    config readable, spreadConvergence sane" in out
    assert "OK    data dir writable" in out
    assert "OK    credentials present for all known venues" in out
    assert "OK    telegram keys present" in out
    # secrets are NEVER printed — names and presence only
    for vid, _k, _s in _DOCTOR_VENUE_ENV:
        assert f"{vid}KeyValue777" not in out
        assert f"{vid}SecretValue888" not in out
    assert "TELEGRAMSECRET" not in out


def test_doctor_broken_config_is_fail(capsys):
    rc = cmd_doctor(_args(config="/nonexistent/config.json"))
    out = capsys.readouterr().out
    assert rc == 1
    assert "FAIL  config unreadable" in out


def test_doctor_missing_credentials_is_warn_not_fail(monkeypatch, capsys):
    _ok_healthcheck(monkeypatch)
    _no_systemctl(monkeypatch)
    for k in ("ASTER_API_KEY", "ASTER_API_SECRET", "BYBIT_API_KEY",
              "BYBIT_SECRET_KEY", "BINANCE_API_KEY", "BINANCE_API_SECRET",
              "OKX_API_KEY", "OKX_API_SECRET", "BITGET_API_KEY",
              "BITGET_API_SECRET", "HYPERLIQUID_PRIVATE_KEY",
              "EDGEX_TRADING_PRIVATE_KEY", "LIGHTER_API_PRIVATE_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("venues.http_util.credentials_file",
                        lambda: "/nonexistent/credentials.json")
    rc = cmd_doctor(_args(config=None))
    out = capsys.readouterr().out
    assert rc == 0  # WARN — demo mode still runnable
    assert "WARN  credentials missing for: aster, bybit, binance" in out
    assert "hyperliquid" in out and "edgex" in out and "lighter" in out


def test_doctor_junk_maker_fields_warn(monkeypatch, capsys):
    _ok_healthcheck(monkeypatch)
    _no_systemctl(monkeypatch)
    cfg = {
        "spreadConvergence": {
            "pollIntervalSec": 0,
            "makerEntryVenues": ["aster"],
            "makerTimeoutSec": 0.2,
            "makerOffsetBps": 9999,
        }
    }
    import cli.botctl as bc

    monkeypatch.setattr(bc, "_load_cfg", lambda p: cfg)
    rc = cmd_doctor(_args(config="dummy"))
    out = capsys.readouterr().out
    assert rc == 0  # junk maker fields are WARNs, not FAILs
    assert "pollIntervalSec must be > 0" in out
    assert "makerTimeoutSec must be ≥ 1" in out
    assert "makerOffsetBps must be a number in [0, 50]" in out
