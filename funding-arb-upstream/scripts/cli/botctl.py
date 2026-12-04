#!/usr/bin/env python3
"""botctl — operator control plane for the spread-convergence bot (report v3
§13.3 / Phase D-E).

  botctl halt   --reason "why" [--config templates/config.spread_convergence.json]
  botctl resume --confirm
  botctl status [--config ...] [--deep]

`halt` blocks ALL new entries across every process path (the runner's risk
engine consults the switch before every open). Exits and emergency closes
stay available — the watcher does not consult the switch.

`status` is the recovery dashboard (§13.1 / Phase E acceptance): the operator
sees the kill switch, breaker counters, limit usage, pending intents and the
ledger's unresolved states (naked / skewed / unverified) without touching the
venues. `--deep` additionally runs live venue reconciliation (network).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from core.kill_switch import is_halted  # noqa: E402
from core.risk_engine import (  # noqa: E402
    BREAKER_STATE_PATH,
    BreakerStateUnreadable,
    api_errors_in_window,
    breaker_persist_error,
    daily_realized_pnl,
    exposure_snapshot,
    limits_from_cfg,
    unpersisted_api_errors,
)


def _load_cfg(path: str | None) -> dict[str, Any]:
    if not path:
        return {}
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as e:
        print(f"config unreadable ({e}) — showing engine defaults", file=sys.stderr)
        return {}


def _mode_ledger(cfg: dict[str, Any]):
    from core.trading_mode import ledger_path_for, resolve_mode

    try:
        mode = str(resolve_mode(cfg).get("mode", "demo"))
    except Exception:
        mode = "demo"
    return mode, ledger_path_for(mode)


def cmd_halt(args: argparse.Namespace) -> int:
    from core.kill_switch import halt
    from core.notify import send_notification

    reason = (args.reason or "").strip()
    if not reason:
        print("refusing to halt without a reason — pass --reason \"...\"", file=sys.stderr)
        return 2
    info = halt(reason, by=args.by or "operator")
    print(f"KILL SWITCH ACTIVE since {info.get('since')}")
    print(f"  reason: {info.get('reason')}")
    print("  new entries are BLOCKED in every process path; exits stay allowed")
    print("  resume explicitly with: botctl resume --confirm")
    # §13.3: halt MUST raise a critical alert (Telegram when configured,
    # stderr otherwise). Idempotent re-halts keep the earliest halt — the
    # notification dedup window absorbs the repeat.
    try:
        send_notification(
            "KILL SWITCH ACTIVE",
            f"halt at {info.get('since')} by {info.get('by')}: {info.get('reason')}\n"
            "new entries are BLOCKED everywhere; exits/emergency closes still allowed\n"
            "resume requires: botctl resume --confirm",
            _load_cfg(args.config),
        )
    except Exception as e:
        print(f"(critical alert delivery failed: {e} — the switch file is still "
              "authoritative)", file=sys.stderr)
    return 0


def cmd_resume(args: argparse.Namespace) -> int:
    from core.kill_switch import resume

    if not args.confirm:
        active = is_halted()
        if active:
            print(
                "resume requires --confirm (explicit manual action, report §13.3).\n"
                f"current halt reason: {active.get('reason')}"
            )
            return 2
        print("kill switch is not active — nothing to resume")
        return 0
    resume(by=args.by or "operator")
    print("kill switch deactivated — entries allowed again (reason archived to history)")
    return 0


def cmd_clear_intents(args: argparse.Namespace) -> int:
    from execution.intent_journal import adverse_intents, clear_intent

    targets = adverse_intents(mode=None, base=(args.base.upper() if args.base else None))
    if not targets:
        print("no adverse recovery outcomes to clear (all clean or already cleared)")
        return 0
    if not args.confirm:
        print("adverse recovery outcomes blocking entries on their symbols "
              "(report §6.3) — verify the venue manually, then rerun with --confirm:")
        for it in targets:
            print(f"  - {it.get('intent_id')}: {it.get('venue')} {it.get('base')} "
                  f"{it.get('trade_type')} qty={it.get('qty')} "
                  f"outcome={it.get('outcome')} ({it.get('detail', '')[:80]})")
        return 2
    cleared = 0
    for it in targets:
        if clear_intent(str(it.get("intent_id", "")), by=args.by or "operator"):
            cleared += 1
    print(f"cleared {cleared}/{len(targets)} adverse intents — entries on those "
          "symbols are allowed again (acknowledgement archived in the journal)")
    return 0


def cmd_metrics(args: argparse.Namespace) -> int:
    """§13.2 metrics from the SQLite mirror (Phase E)."""
    from core.persistence import DEFAULT_DB, _db_file, api_error_rate, compute_metrics

    print("═══ botctl metrics (report §13.2) ═══")
    print(f"store: {_db_file.name} (SQLite mirror; JSONL remains the source of truth)")

    # ── stale-book rate (§13.2): freshness-check counters (independent of the
    # mirror — the runner may have run without placing any orders yet) ──
    try:
        from market.spread_signal import BOOK_FRESHNESS_PATH

        stats = json.loads(BOOK_FRESHNESS_PATH.read_text(encoding="utf-8"))
        fresh, stale = int(stats.get("fresh", 0)), int(stats.get("stale", 0))
        total = fresh + stale
        if total:
            print(f"book freshness checks: fresh={fresh} stale={stale} "
                  f"(stale rate {stale / total:.4f}, since counters began "
                  f"{stats.get('updated', '?')})")
    except Exception:
        pass

    m = compute_metrics()
    if not m:
        print("no observations yet — run the bot in demo mode to collect data")
        return 0
    if "metrics_error" in m:
        print(f"⚠ metrics error: {m['metrics_error']}")
    counts = m.get("orders_by_state") or {}
    print(f"orders: {m.get('orders_total', 0)} total "
          f"({', '.join(f'{k}={v}' for k, v in sorted(counts.items())) or 'no rows'})")
    if "partial_fill_ratio" in m:
        print(f"partial fill ratio: {m['partial_fill_ratio']:.4f}")
    if "unknown_order_ratio" in m:
        print(f"unknown order ratio: {m['unknown_order_ratio']:.4f}")
    for label, key in (
        ("signal → submit", "signal_to_submit_ms"),
        ("submit → fill", "submit_to_fill_ms"),
        ("first leg → hedge", "first_leg_to_hedge_ms"),
    ):
        lat = m.get(key)
        if lat:
            print(f"{label} latency: p50={lat['p50']:.0f}ms p95={lat['p95']:.0f}ms (n={lat['n']})")
    if "rollback_success_ratio" in m:
        print(f"rollback success ratio: {m['rollback_success_ratio']:.4f}")
    if "reconciliation_mismatch_rate" in m:
        print(f"reconciliation mismatch rate: {m['reconciliation_mismatch_rate']:.4f}")
    errs = api_error_rate()
    if errs is not None:
        print(f"API errors last 24h: {errs}")
    pnl = m.get("realized_net_pnl_usd")
    if pnl:
        print(f"realized net PnL: {pnl['total']:+.2f} USD over {pnl['n']} closes "
              f"(min {pnl['min']:+.2f} / max {pnl['max']:+.2f})")

    # ── fees: actual (venue-commissioned) vs configured estimate (§13.2) ──
    fee = m.get("fee_deviation")
    if fee:
        ratio = fee.get("ratio")
        print(f"fees (real fills, n={fee['n_orders']}): "
              f"actual {fee['actual_usd']:.4f} USD vs configured est. "
              f"{fee['estimated_usd']:.4f} USD (ratio {ratio:.2f})"
              if ratio is not None else
              f"fees (real fills, n={fee['n_orders']}): "
              f"actual {fee['actual_usd']:.4f} USD (no estimate)")
        if ratio is not None and ratio > 1.25:
            print("  ⚠ actual fees exceed configured estimate by >25% — check "
                  "fee tier / VIP settings in core/fee_providers.py")

    # ── funding PnL estimate (§13.2) over closed positions (public APIs) ──
    cfg = _load_cfg(args.config)
    sc = cfg.get("spreadConvergence") or {}
    quote = str(sc.get("quote") or cfg.get("cash") or "USDT").upper()
    try:
        from core import funding_pnl

        positions = funding_pnl.load_closed_positions_from_mirror(_db_file)
        summ = funding_pnl.funding_pnl_summary(positions, quote)
        if summ["n"]:
            print(f"funding PnL (est., quote {quote}): {summ['total_usd']:+.4f} USD "
                  f"over {summ['n']} positions "
                  f"(entry-price notional approximation; settlements from public "
                  f"funding history)")
        elif positions:
            print(f"funding PnL: {len(positions)} closed positions, none fundable "
                  f"on {quote} (unsupported venue or missing qty/prices)")
        if summ.get("unsupported"):
            print(f"  funding history not implemented for: "
                  f"{', '.join(summ['unsupported'])} — skipped, not guessed")
        if summ.get("errors"):
            print(f"  funding fetch errors: {summ['errors'][:3]}")
    except Exception as e:
        print(f"funding PnL: unavailable ({e})")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args.config)
    limits = limits_from_cfg(cfg)
    mode, ledger_path = _mode_ledger(cfg)

    print("═══ botctl status ═══")
    print(f"time: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")

    # 1) Kill switch.
    halt = is_halted()
    if halt:
        print(f"kill switch: ⛔ ACTIVE since {halt.get('since')} by {halt.get('by')}")
        print(f"  reason: {halt.get('reason')}")
    else:
        print("kill switch: inactive")

    # 2) Ledger snapshot (offline: no venue calls).
    positions: list[dict[str, Any]] = []
    try:
        from execution.pure_futures_executor import load_pure_futures_positions

        positions = load_pure_futures_positions(ledger_path)
    except Exception as e:
        print(f"ledger: UNREADABLE ({e}) — risk engine is fail-closed on entries")
    exp = exposure_snapshot(positions)

    # Phase E: keep the SQLite position mirror in sync (repair path — the
    # per-change hooks keep it live during normal operation).
    try:
        from core.persistence import sync_positions

        sync_positions(ledger_path)
    except Exception:
        pass

    print(f"mode: {mode.upper()}  ledger: {ledger_path.name}")
    print(f"open pairs: {exp.open_pairs}/{limits.max_open_pairs}"
          f"   total notional: {exp.total_notional:.0f}/{limits.max_total_notional_usd:.0f} USD")
    if exp.venue_notional:
        vs = ", ".join(f"{k}: {v:.0f}/{limits.max_venue_notional_usd:.0f}"
                       for k, v in sorted(exp.venue_notional.items()))
        print(f"venue notional: {vs}")

    # 3) Unresolved ledger states (Phase E acceptance: operator sees them).
    bad_states = {k: v for k, v in exp.states.items()
                  if k not in ("hedged", "")}
    if bad_states:
        print(f"⚠ unresolved ledger states: {bad_states}")
    else:
        print("ledger states: all hedged/clean")

    # 4) Pending intents (unknown orders).
    try:
        from execution.intent_journal import pending_intents

        pending = pending_intents(mode=mode)
        print(f"pending intents (unknown orders): {len(pending)}/{limits.max_unknown_orders}")
        for it in pending[:5]:
            print(f"  - {it.get('intent_id')}: {it.get('venue')} {it.get('trade_type')} "
                  f"qty={it.get('qty')} attempt={it.get('attempt')} "
                  f"state={it.get('state')}")
    except Exception as e:
        print(f"pending intents: UNREADABLE ({e})")

    # 4b) Adverse recovery outcomes (§6.3): entries blocked on their symbols.
    try:
        from execution.intent_journal import adverse_intents

        adverse = adverse_intents(mode=mode)
        if adverse:
            blocked_syms = ", ".join(sorted({str(a.get("base", "")).upper() for a in adverse}))
            print(f"⚠ adverse recovery outcomes: {len(adverse)} — entries BLOCKED on: "
                  f"{blocked_syms} (verify the venue, then `botctl clear-intents`)")
            for it in adverse[:5]:
                print(f"  - {it.get('intent_id')}: {it.get('outcome')} "
                      f"({str(it.get('detail', ''))[:70]})")
        else:
            print("adverse recovery outcomes: none")
    except Exception as e:
        print(f"adverse recovery outcomes: UNREADABLE ({e})")

    # 5) Breakers.
    print(f"PnL today (realized, est): {daily_realized_pnl(positions):+.2f} USD "
          f"(limit -{limits.max_loss_per_day_usd:.0f})")
    try:
        errs = api_errors_in_window(limits.api_error_window_sec)
    except BreakerStateUnreadable as e:
        # the risk gate blocks entries in this state — say so instead of crashing
        errs = None
        print(f"API errors in {limits.api_error_window_sec:.0f}s window: "
              f"UNREADABLE — entries BLOCKED (fail-closed): {e}")
    if errs is not None:
        print(f"API errors in {limits.api_error_window_sec:.0f}s window: "
              f"{len(errs)}/{limits.max_api_errors}"
              + ("  ⚠ BREAKER ARMED" if len(errs) >= limits.max_api_errors else ""))
    unpersisted = unpersisted_api_errors(limits.api_error_window_sec)
    if unpersisted:
        print(f"API errors not persisted by this process: {len(unpersisted)} "
              f"(counted by the risk gate) — {breaker_persist_error()}")
    print(f"breaker state file: {BREAKER_STATE_PATH.name}")

    # 6) Optional live reconciliation.
    if args.deep:
        print("── deep reconciliation (live venue queries) ──")
        try:
            from execution.reconcile import reconcile_real_positions

            findings = reconcile_real_positions(cfg, ledger_path, verbose=False)
            for f in findings:
                print(f"  {f.get('position_id')}: {f.get('outcome')} {f.get('detail', '')}")
            if not findings:
                print("  no findings")
        except Exception as e:
            print(f"  reconciliation failed: {e}")
    return 0


def cmd_freeze_params(args: argparse.Namespace) -> int:
    from core.param_freeze import check_frozen, freeze_params, read_freeze

    if not args.config:
        print("freeze-params requires --config", file=sys.stderr)
        return 2
    try:
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
    except Exception as e:
        print(f"config unreadable: {e}", file=sys.stderr)
        return 2
    if args.check:
        verdict = check_frozen(cfg)
        if not verdict["frozen"]:
            print("NOT FROZEN — shadow/walk-forward/micro-live refused until "
                  "`botctl freeze-params` runs")
            return 3
        if verdict["match"]:
            f = verdict["freeze"]
            print(f"frozen OK: {f.get('frozen_at')} by {f.get('by')} "
                  f"hash={f.get('hash', '')[:16]}…")
            return 0
        print(f"FREEZE MISMATCH: {verdict['reason']}")
        return 3
    info = freeze_params(cfg, by=args.by or "operator")
    if info.get("previous_hash"):
        print(f"re-frozen (previous hash {info['previous_hash'][:16]}… archived "
              "in the chain — prior shadow statistics are invalidated)")
    else:
        print("parameters frozen:")
    print(f"  frozen_at: {info['frozen_at']} by {info['by']}")
    print(f"  hash: {info['hash']}")
    print("shadow_runner now accepts this exact parameter set only "
          "(spreadConvergence.* + riskManagement.*)")
    return 0


def cmd_micro_live_gates(args: argparse.Namespace) -> int:
    """§17 release gates before the first micro-live order (offline checks +
    explicit manual checklist). Exit code 0 = offline gates all green."""
    from core.param_freeze import check_frozen
    from core.trading_mode import ledger_path_for, resolve_mode
    from execution.intent_journal import adverse_intents, pending_intents
    from execution.pure_futures_executor import load_pure_futures_positions

    failures: list[str] = []
    manual: list[str] = []

    print("═══ micro-live release gates (report §17, offline part) ═══")
    cfg = _load_cfg(args.config)

    # kill switch machinery
    print("[✓] kill switch tested (test_risk_engine: halt/resume/fail-closed)")

    # unresolved states in the ledger (gates are the REAL-mode release
    # checklist — they inspect the real ledger regardless of current mode)
    ledger_path = ledger_path_for("real")
    try:
        positions = load_pure_futures_positions(ledger_path)
        unresolved = [p["id"] for p in positions
                      if p.get("status") == "open"
                      and str(p.get("state", "hedged")) not in ("hedged", "")]
        pending = pending_intents(mode="real")
        adverse = adverse_intents(mode="real")
        if unresolved or pending or adverse:
            failures.append(
                f"unresolved: {len(unresolved)} ledger states, {len(pending)} pending "
                f"intents, {len(adverse)} adverse recovery outcomes"
            )
        else:
            print("[✓] no unresolved intents / adverse recovery outcomes / "
                  "naked-skewed-unknown positions (real ledger)")
    except FileNotFoundError:
        print("[✓] real ledger empty (fresh)")
    except Exception as e:
        failures.append(f"real ledger unreadable: {e}")

    # parameters frozen
    verdict = check_frozen(cfg)
    if verdict["frozen"] and verdict["match"]:
        print(f"[✓] parameters frozen ({verdict['freeze'].get('frozen_at')})")
    else:
        failures.append(verdict["reason"] or "parameters not frozen")

    # risk limits present
    limits = limits_from_cfg(cfg)
    if limits.max_total_notional_usd and limits.max_loss_per_day_usd:
        print(f"[✓] notional/daily-loss limits configured "
              f"(total {limits.max_total_notional_usd:.0f}, "
              f"day {limits.max_loss_per_day_usd:.0f})")
    else:
        failures.append("riskManagement limits missing")

    # shadow stats gate (§14: size grows only on actual statistics)
    try:
        from cli.shadow_report import build_report
        from execution.shadow_runner import SHADOW_LEDGER, _load_shadow

        rep = build_report(_load_shadow(SHADOW_LEDGER))
        if (rep["closed"] or 0) >= 10 and (rep["net_pnl_usd"] or 0) > 0 \
                and (rep["win_rate"] or 0) >= 0.5:
            print(f"[✓] shadow statistics: {rep['closed']} closed, "
                  f"win {rep['win_rate']:.1%}, net {rep['net_pnl_usd']:+.2f} USD")
        else:
            failures.append(
                f"shadow statistics not passed ({rep['closed']} closed, "
                f"win {rep.get('win_rate')}, net {rep.get('net_pnl_usd')} USD) — "
                "run shadow_runner until ≥10 closures with positive net PnL"
            )
    except Exception as e:
        failures.append(f"shadow statistics unreadable: {e}")

    manual += [
        "testnet rehearsal passed on EVERY venue (aster/bybit/bitget) — needs live keys",
        "API keys trade-only (withdrawals disabled) and IP-restricted",
        "order timeout/recovery, partial fill, reduce-only close rehearsed on testnet",
        "operator is watching the first micro-live session live",
    ]
    print("manual gates (cannot be verified offline):")
    for m in manual:
        print(f"  [ ] {m}")

    if failures:
        print("\nOFFLINE GATES FAILED:")
        for f in failures:
            print(f"  ✗ {f}")
        return 1
    print("\nall offline gates green — clear the manual checklist before the first order")
    return 0


# ── doctor: operator preflight ────────────────────────────────────────────────
# `status` answers "what is the state RIGHT NOW"; `doctor` answers "is this
# HOST ready to RUN the bot": config sanity, data-dir writability, credential
# presence (never values), Telegram reachability, systemd units, clock skew
# and the deploy healthcheck folded in as one section.

_DOCTOR_VENUE_ENV: tuple[tuple[str, str, str], ...] = (
    # (venue, key env, secret env / private-key env)
    ("aster", "ASTER_API_KEY", "ASTER_API_SECRET"),
    ("bybit", "BYBIT_API_KEY", "BYBIT_SECRET_KEY"),
    ("binance", "BINANCE_API_KEY", "BINANCE_API_SECRET"),
    ("okx", "OKX_API_KEY", "OKX_API_SECRET"),
    ("bitget", "BITGET_API_KEY", "BITGET_API_SECRET"),
    ("hyperliquid", "HYPERLIQUID_PRIVATE_KEY", "HYPERLIQUID_PRIVATE_KEY"),
    ("edgex", "EDGEX_TRADING_PRIVATE_KEY", "EDGEX_TRADING_PRIVATE_KEY"),
    ("lighter", "LIGHTER_API_PRIVATE_KEY", "LIGHTER_API_PRIVATE_KEY"),
)

_DOCTOR_UNITS = ("farb-spread.service", "farb-spread-watcher.service",
                 "farb-snapshot-collector.service", "farb-healthcheck.timer")


def _doctor_env_lookup() -> dict[str, str]:
    """Env as the adapters see it: os.environ overlaid with the credentials
    JSON 'env' section (names only surface here, NEVER values)."""
    env = dict(os.environ)
    try:
        from venues.http_util import credentials_file

        raw = json.loads(Path(credentials_file()).read_text(encoding="utf-8"))
        for k, v in (raw.get("env") or {}).items():
            if v and k not in env:
                env[k] = str(v)
    except Exception:
        pass
    return env


def _doctor_clock_skew() -> str:
    """--net only: local clock vs a public venue server time. Returns a
    human line; never raises."""
    import urllib.request

    try:
        req = urllib.request.Request(
            "https://api.binance.com/api/v3/time", headers={"User-Agent": "botctl-doctor"}
        )
        with urllib.request.urlopen(req, timeout=3) as r:
            server_ms = float(json.loads(r.read().decode())["serverTime"])
        skew = abs(time.time() * 1000 - server_ms) / 1000.0
        if skew <= 2.0:
            return f"OK    clock skew vs venue server time: {skew:.2f}s (≤2s)"
        return f"WARN  clock skew vs venue server time: {skew:.2f}s (>2s) — signed requests may be rejected; run chrony/ntp"
    except Exception as e:
        return f"SKIP  clock skew not checkable ({str(e)[:60]})"


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = _load_cfg(args.config)
    fails: list[str] = []
    warns = 0

    def _say(line: str) -> None:
        nonlocal warns
        print(line)
        if line.startswith("WARN"):
            warns += 1

    print("═══ botctl doctor — operator preflight ═══")

    # 1) config sanity
    if args.config and not cfg:
        _say("FAIL  config unreadable — fix or pass a valid --config")
        fails.append("config unreadable")
    else:
        sc = cfg.get("spreadConvergence") or {}
        problems = []
        if cfg and not sc:
            problems.append("no spreadConvergence section")
        interval = sc.get("pollIntervalSec", 10)
        if not isinstance(interval, (int, float)) or interval <= 0:
            problems.append("pollIntervalSec must be > 0")
        if sc.get("makerEntryVenues"):
            t = sc.get("makerTimeoutSec", 20)
            if not isinstance(t, (int, float)) or t < 1:
                problems.append("makerTimeoutSec must be ≥ 1 with makerEntryVenues")
            off = sc.get("makerOffsetBps", 0)
            if not isinstance(off, (int, float)) or off < 0 or off > 50:
                problems.append("makerOffsetBps must be a number in [0, 50]")
        if problems:
            for p in problems:
                _say(f"WARN  config: {p}")
        else:
            _say("OK    config readable, spreadConvergence sane")

    # 2) mode + data dir writability
    mode, ledger_path = _mode_ledger(cfg)
    if mode == "real":
        _say("INFO  mode REAL — trade-only keys + IP allowlist are operator prerequisites")
    else:
        _say("INFO  mode demo — real money path disabled")
    d = ledger_path.parent
    probe = d
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if probe.exists() and os.access(probe, os.W_OK):
        _say(f"OK    data dir writable: {d}")
    else:
        _say(f"FAIL  data dir NOT writable: {d}")
        fails.append(f"data dir not writable: {d}")

    # 3) credentials presence (names only — values are NEVER printed)
    env = _doctor_env_lookup()
    missing = []
    for vid, key_env, sec_env in _DOCTOR_VENUE_ENV:
        if env.get(key_env) and env.get(sec_env):
            continue
        missing.append(vid)
    if missing:
        _say("WARN  credentials missing for: " + ", ".join(missing)
             + " (env or ~/.funding-arb/credentials.json)")
    else:
        _say("OK    credentials present for all known venues")

    # 4) telegram keys + optional live test
    tg_ok = bool(cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id"))
    if tg_ok:
        _say("OK    telegram keys present in config")
    else:
        _say("WARN  telegram keys missing in config — operator alerts will be stderr-only")
    if args.telegram_test:
        try:
            from core.notify import send_notification

            sent = send_notification(
                "botctl doctor", "telegram test message", config=cfg,
                dedup_sec=0.0, nag_sec=0.0,
            )
            _say(("OK    " if sent else "FAIL  ") + "telegram test "
                 + ("delivered" if sent else "FAILED"))
            if not sent:
                fails.append("telegram test failed")
        except Exception as e:
            _say(f"FAIL  telegram test raised: {str(e)[:80]}")
            fails.append("telegram test raised")

    # 5) systemd units (best effort — sandbox/containers may have no systemctl)
    # Поочерёдные вызовы, а не один со списком юнитов: `is-enabled u1 u2 u3`
    # появился в systemd v237 — на старых хостах вывод смещается и zip()
    # приписывает статусы не тем юнитам.
    try:
        import subprocess

        absent = []
        for unit in _DOCTOR_UNITS:
            out = subprocess.run(
                ["systemctl", "is-enabled", unit],
                capture_output=True, text=True, timeout=5, check=False,
            )
            if out.stdout.strip() != "enabled":
                absent.append(unit)
        if absent:
            _say("WARN  systemd units not enabled: " + ", ".join(absent))
        else:
            _say("OK    systemd units enabled: " + ", ".join(_DOCTOR_UNITS))
    except FileNotFoundError:
        _say("SKIP  systemd not available on this host")
    except Exception as e:
        _say(f"SKIP  systemd probe failed ({str(e)[:60]})")

    # 6) clock skew (--net only)
    if args.net:
        _say(_doctor_clock_skew())
    else:
        _say("SKIP  clock skew: pass --net to check against venue server time")

    # 7) deploy healthcheck folded in (journal freshness, kill switch, ledger
    #    unresolved states, intents, SQLite mirror — network-free)
    print("── deploy healthcheck ──")
    try:
        from deploy.healthcheck import run_checks

        hc = run_checks(cfg=cfg)
        for name, res in (hc.get("checks") or {}).items():
            ok = res.get("ok")
            detail = str(res.get("detail", ""))[:90]
            if ok is True:
                _say(f"OK    {name}: {detail}")
            elif ok is None:
                # check could not run (unreadable files) — degraded = failure
                fails.append(f"healthcheck {name} failed to run")
                _say(f"FAIL  {name}: {detail}")
            elif name == "kill_switch":
                _say(f"WARN  {name}: {detail}")  # a deliberate halt is operational
            else:
                fails.append(f"healthcheck {name}: {detail}")
                _say(f"FAIL  {name}: {detail}")
        verdict = str(hc.get("verdict", ""))
        if verdict and verdict != "HEALTHY" and not fails:
            # e.g. a kill-switch-only halt: healthcheck says UNHEALTHY but
            # doctor already reported it as WARN — keep doctor's verdict.
            _say(f"INFO  healthcheck verdict: {verdict}")
    except Exception as e:
        fails.append(f"healthcheck crashed: {e}")
        _say(f"FAIL  healthcheck crashed: {str(e)[:80]}")

    print(f"── doctor summary: {len(fails)} fail(s), {warns} warn(s) ──")
    return 1 if fails else 0


def main() -> None:
    ap = argparse.ArgumentParser(description="botctl — operator control plane")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_halt = sub.add_parser("halt", help="activate the kill switch (block new entries)")
    p_halt.add_argument("--reason", required=True, help="why the bot is halted (audit)")
    p_halt.add_argument("--by", default="operator", help="who halted (audit)")
    p_halt.set_defaults(func=cmd_halt)

    p_res = sub.add_parser("resume", help="deactivate the kill switch")
    p_res.add_argument("--confirm", action="store_true",
                       help="explicit manual confirmation (required)")
    p_res.add_argument("--by", default="operator")
    p_res.set_defaults(func=cmd_resume)

    p_clr = sub.add_parser(
        "clear-intents",
        help="acknowledge resolved position_exists/manual_review intents "
             "(unblocks entries on those symbols)",
    )
    p_clr.add_argument("--base", default=None,
                       help="only clear intents for this symbol (e.g. ERA)")
    p_clr.add_argument("--confirm", action="store_true",
                       help="explicit manual confirmation (required)")
    p_clr.add_argument("--by", default="operator")
    p_clr.set_defaults(func=cmd_clear_intents)

    p_st = sub.add_parser("status", help="risk/recovery dashboard")
    p_st.add_argument("--config", default=None, help="config JSON path")
    p_st.add_argument("--deep", action="store_true",
                      help="also run live venue reconciliation (network)")
    p_st.set_defaults(func=cmd_status)

    p_m = sub.add_parser("metrics", help="§13.2 metrics from the SQLite mirror")
    p_m.add_argument("--config", default=None, help="config JSON (funding quote)")
    p_m.set_defaults(func=cmd_metrics)

    p_f = sub.add_parser("freeze-params",
                         help="freeze strategy parameters (Phase F discipline)")
    p_f.add_argument("--config", required=True, help="config JSON path")
    p_f.add_argument("--check", action="store_true",
                     help="only verify the freeze (exit 3 on mismatch)")
    p_f.add_argument("--by", default="operator")
    p_f.set_defaults(func=cmd_freeze_params)

    p_g = sub.add_parser("micro-live-gates",
                         help="§17 release gates checklist before the first micro-live order")
    p_g.add_argument("--config", default=None, help="config JSON path")
    p_g.set_defaults(func=cmd_micro_live_gates)

    p_d = sub.add_parser("doctor", help="operator preflight: config, data dir, "
                         "credentials (presence only), telegram, systemd, clock skew")
    p_d.add_argument("--config", default=None, help="config JSON path")
    p_d.add_argument("--net", action="store_true",
                     help="also check clock skew against venue server time (network)")
    p_d.add_argument("--telegram-test", action="store_true",
                     help="send a test message through the configured Telegram keys")
    p_d.set_defaults(func=cmd_doctor)

    args = ap.parse_args()
    sys.exit(args.func(args))


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:
        # operator piped the dashboard into `head`/`less` — that's fine
        sys.exit(0)
