#!/usr/bin/env python3
"""Credential status bridge for the web terminal (READ-ONLY).

Scans the same credential chain as the trading runtime
(core/credentials.py: env > keyring > systemd-creds > age > credentials.json)
and prints a JSON report of which venues are ready for REAL mode.

SECURITY CONTRACT (keep it, always):
  - secret-kind keys (API secrets, passphrases, private keys, mnemonics)
    are reported as presence booleans ONLY — the value never reaches stdout;
  - identifier-kind keys (API keys, account ids, wallet addresses) get a
    short fingerprint "abcd…wxyz" so the user can tell WHICH key is stored;
  - this script never writes, moves or deletes anything.

Usage:
  python3 scripts/cli/credential_status.py
  python3 scripts/cli/credential_status.py --pretty
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.credentials import get_credential  # noqa: E402
from core.trading_mode import VENUE_CRED_KEYS  # noqa: E402

# ---------------------------------------------------------------------------
# Venue metadata for the UI. "required" mirrors what each venue module really
# needs to place orders (a superset of the fail-fast VENUE_CRED_KEYS).
# kind: "identifier" -> fingerprint allowed; "secret" -> presence only.
# ---------------------------------------------------------------------------

VENUE_SPEC: list[dict] = [
    {
        "id": "aster",
        "name": "AsterDex",
        "type": "cex",
        "keys": [
            ("ASTER_API_KEY", "identifier", "API key"),
            ("ASTER_API_SECRET", "secret", "API secret"),
        ],
    },
    {
        "id": "bybit",
        "name": "Bybit",
        "type": "cex",
        "keys": [
            ("BYBIT_API_KEY", "identifier", "API key"),
            ("BYBIT_SECRET_KEY", "secret", "Secret key"),
        ],
    },
    {
        "id": "binance",
        "name": "Binance",
        "type": "cex",
        "keys": [
            ("BINANCE_API_KEY", "identifier", "API key"),
            ("BINANCE_API_SECRET", "secret", "API secret"),
        ],
    },
    {
        "id": "bitget",
        "name": "Bitget",
        "type": "cex",
        "keys": [
            ("BITGET_API_KEY", "identifier", "API key"),
            ("BITGET_SECRET_KEY", "secret", "Secret key"),
            ("BITGET_PASSPHRASE", "secret", "Passphrase"),
        ],
    },
    {
        "id": "okx",
        "name": "OKX",
        "type": "cex",
        "keys": [
            ("OKX_API_KEY", "identifier", "API key"),
            ("OKX_SECRET_KEY", "secret", "Secret key"),
            ("OKX_PASSPHRASE", "secret", "Passphrase"),
        ],
    },
    {
        "id": "hyperliquid",
        "name": "Hyperliquid",
        "type": "dex",
        # venue module signs with the wallet private key (EIP-712)
        "keys": [
            ("HYPERLIQUID_PRIVATE_KEY", "secret", "Private key (0x…)"),
        ],
        "optional_keys": [
            ("HYPERLIQUID_API_KEY", "identifier", "API wallet address"),
            ("HYPERLIQUID_API_SECRET", "secret", "API wallet key"),
        ],
    },
    {
        "id": "lighter",
        "name": "Lighter",
        "type": "dex",
        "keys": [
            ("LIGHTER_API_PRIVATE_KEY", "secret", "API private key"),
        ],
        "optional_keys": [
            ("LIGHTER_ACCOUNT_INDEX", "identifier", "Account index"),
            ("LIGHTER_L1_ADDRESS", "identifier", "L1 address"),
        ],
    },
    {
        "id": "edgex",
        "name": "EdgeX",
        "type": "dex",
        "keys": [
            ("EDGEX_ACCOUNT_ID", "identifier", "Account ID"),
            ("EDGEX_TRADING_PRIVATE_KEY", "secret", "Trading private key"),
        ],
    },
    {
        "id": "dydx",
        "name": "dYdX v4",
        "type": "dex",
        # venue code requires mnemonic AND bech32 address; live also needs
        # the explicit DYDX_ENABLE_LIVE=1 opt-in flag.
        "keys": [
            ("DYDX_MNEMONIC", "secret", "Mnemonic (24 words)"),
            ("DYDX_ADDRESS", "identifier", "dydx1… address"),
        ],
        "flags": [
            ("DYDX_ENABLE_LIVE", "Live opt-in (DYDX_ENABLE_LIVE=1)", True),
        ],
    },
]

TELEGRAM_SPEC = {
    "id": "telegram",
    "keys": [
        ("TELEGRAM_BOT_TOKEN", "secret", "Bot token"),
        ("TELEGRAM_CHAT_ID", "identifier", "Chat ID"),
    ],
}

BACKEND_NOTES = {
    "keyring": "Системный кейчейн (macOS Keychain / Windows Credential Manager / Secret Service)",
    "systemd-creds": "Привязка к машине Linux (TPM2 / machine-id)",
    "age": "Шифрованный файл ~/.funding-arb/credentials.enc",
    "json": "Открытый JSON ~/.funding-arb/credentials.json — перенесите ключи в keyring/age",
    "none": "Не найдено хранилищ — установите keyring, systemd-creds или age",
}


def _fingerprint(value: str) -> str:
    v = value.strip()
    if len(v) < 12:
        return "••••"
    return f"{v[:4]}…{v[-4:]}"


def _key_status(name: str, kind: str) -> dict:
    raw_env = os.environ.get(name)
    val = get_credential(name)  # env first, then store chain
    present = bool(val and str(val).strip())
    src = None
    if present:
        src = "env" if (raw_env and raw_env.strip()) else "store"
    out: dict = {
        "name": name,
        "kind": kind,
        "present": present,
        "source": src,
        "mask": None,
    }
    if present and kind == "identifier":
        out["mask"] = _fingerprint(str(val))
    return out


def _detect_backend() -> str:
    """Same priority order as cli/setup_credentials.py."""
    try:
        import keyring  # noqa: F401

        keyring.get_password("funding-arb", "__probe__")
        return "keyring"
    except Exception:
        pass
    if sys.platform == "linux":
        import shutil

        if shutil.which("systemd-creds"):
            return "systemd-creds"
    import shutil

    if shutil.which("age") and shutil.which("age-keygen"):
        return "age"
    if (Path.home() / ".funding-arb" / "credentials.json").exists():
        return "json"
    return "none"


def build_report() -> dict:
    backend = _detect_backend()
    venues_out = []
    for spec in VENUE_SPEC:
        vid = spec["id"]
        keys = []
        for name, kind, label in spec.get("keys", []):
            st = _key_status(name, kind)
            st["label"] = label
            keys.append(st)
        optional = []
        for name, kind, label in spec.get("optional_keys", []):
            st = _key_status(name, kind)
            st["label"] = label
            optional.append(st)
        flags = []
        for name, label, required in spec.get("flags", []):
            raw = (os.environ.get(name) or "").strip().lower()
            flags.append(
                {"name": name, "label": label, "required": required, "on": raw in ("1", "true", "yes")}
            )
        # REAL-ready = every required key present AND required flags enabled.
        # failFastMissing (trading_mode.VENUE_CRED_KEYS) is reported separately:
        # it is what assert_real_mode_ready() aborts on, which is a narrower
        # list for some venues (e.g. dYdX also needs the address at order time).
        required_missing = [k["name"] for k in keys if not k["present"]]
        flag_missing = [f["name"] for f in flags if f["required"] and not f["on"]]
        ff_missing = [k for k in VENUE_CRED_KEYS.get(vid, ()) if not (get_credential(k) or "").strip()]
        venues_out.append(
            {
                "id": vid,
                "name": spec["name"],
                "type": spec["type"],
                "ready": not required_missing and not flag_missing,
                "missing": required_missing + flag_missing,
                "failFastMissing": ff_missing,
                "keys": keys,
                "optionalKeys": optional,
                "flags": flags,
            }
        )

    tg_keys = []
    for name, kind, label in TELEGRAM_SPEC["keys"]:
        st = _key_status(name, kind)
        st["label"] = label
        tg_keys.append(st)

    return {
        "ok": True,
        "backend": {
            "id": backend,
            "note": BACKEND_NOTES.get(backend, backend),
        },
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "venues": venues_out,
        "telegram": {"keys": tg_keys, "ready": all(k["present"] for k in tg_keys)},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="funding-arb credential status (read-only)")
    parser.add_argument("--pretty", action="store_true", help="Indent JSON output")
    args = parser.parse_args()

    try:
        report = build_report()
    except Exception as e:  # noqa: BLE001 — the bridge must always answer JSON
        print(
            json.dumps({"ok": False, "reason": f"{type(e).__name__}: {e}"}),
        )
        return 1

    print(json.dumps(report, ensure_ascii=False, indent=2 if args.pretty else None))
    return 0


if __name__ == "__main__":
    sys.exit(main())
