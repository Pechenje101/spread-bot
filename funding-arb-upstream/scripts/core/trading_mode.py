#!/usr/bin/env python3
"""Trading mode resolution — two explicit modes: "demo" and "real".

  demo — paper trading: real order books / prices, simulated fills, virtual
         balance. ANY amount and ANY coin can be tested; no exchange keys
         required; nothing is ever sent to an exchange.
  real — live trading: real orders, real fills, real margin checks.

Resolution precedence (highest first):
  1. FARB_MODE env                  ("demo" | "real")
  2. FARB_LIVE=1 / FARB_DRY_RUN=1   (legacy env switches, kept for compat)
  3. config "mode"                  (explicit field, recommended)
  4. config "dry_run"               (legacy boolean: true→demo, false→real)
  5. default                        ("demo" — safe by default)

The resolved mode is the single source of truth for:
  - which ledger is used  (demo → positions.demo.json, real → positions.json)
  - whether orders are sent (executor dry_run flag = mode != "real")
  - whether demo PnL accounting is applied (demo mode only)

Backward compatibility: old configs with only "dry_run" keep working; the
runner/CLI banner reports the resolved mode and where it came from.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

MODE_DEMO = "demo"
MODE_REAL = "real"
_MODES = (MODE_DEMO, MODE_REAL)

# ---------------------------------------------------------------------------
# Live-ready venue allowlist (review §5 P0.1 / §10 Phase A-1, A-2).
#
# A venue is live-ready ONLY when its adapter implements the full safety
# contract:
#   * venue-confirmed fills: order-status polling, tri-state
#     filled/partial/unknown (submit acceptance is NEVER a fill);
#   * reduce-only close orders (a close can never flip the position);
#   * a positions API that raises on error (unknown ≠ verified flat).
#
# Currently proven: aster (order polling + reduceOnly + partial/unknown),
# bybit (realtime polling + reduceOnly + partial/unknown), bitget (order
# detail polling + reduceOnly + partial classification).
#
# binance/okx/hyperliquid/lighter/edgex/dydx are demo-only until their
# adapters complete the same contract (see review §5 P0.1–P0.3, §6 P1.4).
LIVE_READY_VENUES: frozenset[str] = frozenset({"aster", "bybit", "bitget"})

# Explicit operator override for the allowlist (e.g. after an audited fix on
# a branch). Not a substitute for the safety contract — use at your own risk.
LIVE_VENUE_OVERRIDE_ENV = "FARB_ALLOW_UNSAFE_VENUES_LIVE"

# Deployment environment marker (review report §4 P0.2): FARB_ENV=production
# is the operator's declaration that this machine trades real funds. The
# unsafe-venue override is FORBIDDEN there — it exists for testnet/staging
# rehearsals only.
PRODUCTION_ENV_VALUE = "production"


def deployment_env() -> str:
    """Declared deployment environment: FARB_ENV, default 'development'."""
    return os.environ.get("FARB_ENV", "development").strip().lower()


def non_live_ready_venues(venue_ids: list[str] | tuple[str, ...]) -> list[str]:
    """Venues from the list that are NOT allowed to send live orders."""
    return [
        v for v in (str(x).strip().lower() for x in venue_ids)
        if v and v not in LIVE_READY_VENUES
    ]


_override_alerted = False


def _alert_override_once() -> None:
    """Critical alert on every process that activates the override (P0.2)."""
    global _override_alerted
    if _override_alerted:
        return
    _override_alerted = True
    print(
        "CRITICAL: FARB_ALLOW_UNSAFE_VENUES_LIVE=1 is ACTIVE — live orders are "
        "allowed on venues WITHOUT the proven execution-safety contract "
        "(acceptance may be treated as fill, closes may lack reduce-only). "
        "Testnet/staging use only — never production.",
        file=sys.stderr,
    )


def live_venue_override_enabled() -> bool:
    if os.environ.get(LIVE_VENUE_OVERRIDE_ENV, "") != "1":
        return False
    if deployment_env() == PRODUCTION_ENV_VALUE:
        # Fail-closed: production must never run with the unsafe-venue
        # override (review report §4 P0.2). Remove the override or move the
        # deployment back to a staging environment.
        raise SystemExit(
            f"{LIVE_VENUE_OVERRIDE_ENV}=1 is FORBIDDEN in production "
            f"(FARB_ENV={PRODUCTION_ENV_VALUE}). Remove the override — "
            "unsafe venues must complete the execution safety contract "
            "before live trading."
        )
    _alert_override_once()
    return True


def assert_live_ready_venues(
    venue_ids: list[str] | tuple[str, ...],
    context: str = "real mode",
) -> None:
    """Refuse live orders on venues without the full safety contract.

    Phase A gate: binance/okx/hyperliquid/lighter/edgex/dydx adapters still
    record acceptance as fill, lack reduce-only closes or swallow position
    API errors — opening REAL spread pairs through them is disabled.
    Demo/paper mode stays available for every venue.
    """
    unsafe = non_live_ready_venues(venue_ids)
    if not unsafe:
        return
    if live_venue_override_enabled():
        return
    raise SystemExit(
        f"{context}: live orders are BLOCKED for non-live-ready venue(s): "
        + ", ".join(sorted(set(unsafe)))
        + "\nTheir adapters do not yet implement the full execution safety "
        "contract (venue-confirmed fills / reduce-only closes / verified "
        "positions)."
        + "\nAllowed venues: " + ", ".join(sorted(LIVE_READY_VENUES))
        + f"\nTo override anyway (dangerous), set {LIVE_VENUE_OVERRIDE_ENV}=1."
    )


# ---------------------------------------------------------------------------
# Legacy execution-path block (review §5 P0.4 / §10 Phase A-7).
#
# pure_futures_executor (funding-spread legacy path) predates the safety
# core: partial/unknown legs are not always reconciled, rollback targets the
# requested size instead of the executed one, close does not always verify
# flat. Real trading through it is DISABLED; demo/paper remains available.
# Use the spread-convergence runner instead.
LEGACY_REAL_BLOCK_MSG = (
    "REAL mode is disabled for the legacy pure-futures path: it does not yet "
    "implement the execution safety core (verified fills, actual-size "
    "rollback, verified flat closes).\n"
    "Use the spread-convergence runner instead:\n"
    "  python3 scripts/execution/run_spread_convergence.py --config <cfg>\n"
    "Demo/paper mode (dry_run) remains available for this path."
)


def assert_not_real_mode(mode: str, *, product: str = "legacy pure-futures") -> None:
    """Hard-block real trading on a legacy execution path (fail-closed)."""
    if is_real(mode):
        raise SystemExit(f"{product}: {LEGACY_REAL_BLOCK_MSG}")

# Minimum credentials each venue needs for REAL mode (public market data works
# without them, but placing orders requires the trading keys).
VENUE_CRED_KEYS: dict[str, tuple[str, ...]] = {
    "aster": ("ASTER_API_KEY", "ASTER_API_SECRET"),
    "bybit": ("BYBIT_API_KEY", "BYBIT_SECRET_KEY"),
    "binance": ("BINANCE_API_KEY", "BINANCE_API_SECRET"),
    "bitget": ("BITGET_API_KEY", "BITGET_SECRET_KEY", "BITGET_PASSPHRASE"),
    "okx": ("OKX_API_KEY", "OKX_SECRET_KEY", "OKX_PASSPHRASE"),
    "hyperliquid": ("HYPERLIQUID_PRIVATE_KEY",),
    "lighter": ("LIGHTER_API_PRIVATE_KEY",),
    "edgex": ("EDGEX_ACCOUNT_ID", "EDGEX_TRADING_PRIVATE_KEY"),
    "dydx": ("DYDX_MNEMONIC",),
}


def normalize_mode(value: Any) -> str | None:
    """Validate a mode candidate; None if it is not a valid mode value."""
    m = str(value or "").strip().lower()
    return m if m in _MODES else None


def resolve_mode(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Resolve the trading mode. Returns {"mode": ..., "source": ...}."""
    env_mode = normalize_mode(os.environ.get("FARB_MODE"))
    if env_mode:
        return {"mode": env_mode, "source": "env FARB_MODE"}

    if os.environ.get("FARB_LIVE") == "1":
        return {"mode": MODE_REAL, "source": "env FARB_LIVE=1"}
    if os.environ.get("FARB_DRY_RUN") == "1":
        return {"mode": MODE_DEMO, "source": "env FARB_DRY_RUN=1"}

    cfg = cfg or {}
    cfg_mode = normalize_mode(cfg.get("mode"))
    if cfg_mode:
        return {"mode": cfg_mode, "source": "config mode"}

    # Legacy boolean field: dry_run=true → demo, dry_run=false → real.
    if "dry_run" in cfg:
        return {
            "mode": MODE_DEMO if bool(cfg.get("dry_run")) else MODE_REAL,
            "source": "config dry_run (legacy)",
        }

    return {"mode": MODE_DEMO, "source": "default (safe)"}


def resolved_mode(cfg: dict[str, Any] | None = None) -> str:
    """Convenience: just the mode string."""
    return resolve_mode(cfg)["mode"]


def is_demo(mode: str) -> bool:
    return mode == MODE_DEMO


def is_real(mode: str) -> bool:
    return mode == MODE_REAL


def mode_dry_run(mode: str) -> bool:
    """Bridge to the executor's dry_run flag: demo simulates, real sends."""
    return mode != MODE_REAL


def position_mode(pos: dict[str, Any]) -> str:
    """Mode of a stored position record.

    New records carry "mode" explicitly; legacy records only have the
    "dry_run" boolean (true→demo, false→real). Demo default for missing
    fields is the safe choice (never send real orders for a paper position).
    """
    m = normalize_mode(pos.get("mode"))
    if m:
        return m
    return MODE_DEMO if bool(pos.get("dry_run", True)) else MODE_REAL


DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "spread-convergence"


def ledger_path_for(mode: str, data_dir: Path | None = None) -> Path:
    """Separate ledgers: demo paper positions never mix with real ones."""
    base = Path(data_dir) if data_dir else DATA_DIR
    return base / ("positions.demo.json" if is_demo(mode) else "positions.json")


def missing_credentials(venue_id: str) -> list[str]:
    """Env vars that must be present for REAL trading on this venue."""
    keys = VENUE_CRED_KEYS.get(str(venue_id).strip().lower(), ())
    return [k for k in keys if not os.environ.get(k)]


def assert_real_mode_ready(cfg: dict[str, Any]) -> None:
    """Fail fast when mode=real but venue keys are missing.

    Config errors must abort BEFORE any order is attempted — a half-configured
    real run is the worst possible state for a live bot.
    """
    sc = cfg.get("spreadConvergence") or {}
    venues = [str(v).strip().lower() for v in (sc.get("venues") or [])]
    problems: list[str] = []
    for v in venues:
        missing = missing_credentials(v)
        if missing:
            problems.append(f"{v}: missing {', '.join(missing)}")
    if problems:
        raise SystemExit(
            "REAL mode requires exchange API keys:\n  "
            + "\n  ".join(problems)
            + "\nSet them via credentials (core/credentials.py) or switch "
            'mode to "demo".'
        )
    # Phase A (review §10): only adapters with the proven safety contract may
    # send live orders. Demo stays available for every venue.
    assert_live_ready_venues(venues, context="REAL mode")
    if sys.stdin and sys.stdin.isatty() and os.environ.get("FARB_LIVE_CONFIRM") != "1":
        # Interactive extra guard: a real run from a terminal must be deliberate.
        # Automated/systemd runs set FARB_LIVE_CONFIRM=1.
        print(
            "⚠  REAL trading mode — orders will be sent to exchanges.\n"
            "   Set FARB_LIVE_CONFIRM=1 to skip this pause."
        )
        try:
            answer = input("   Type 'yes' to continue: ").strip().lower()
        except EOFError:
            answer = ""
        if answer != "yes":
            raise SystemExit("REAL mode not confirmed — aborted.")
