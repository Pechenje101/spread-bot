import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from core.file_lock import lock_exclusive, unlock

# ---------------------------------------------------------------------------
# Module-level dedup cache
# ---------------------------------------------------------------------------
_notification_cache: dict[str, tuple[float, str]] = {}
_cache_lock = threading.Lock()
_DEFAULT_DEDUP_SEC = 300.0  # 5 minutes
# §nag: a STICKY adverse condition (same normalized body) must not spam
# Telegram every dedup window. It re-pushes at most every nag interval
# (30 min by default); a genuinely CHANGED body (new error text, new state)
# always goes through immediately, so escalations are never throttled.
_DEFAULT_NAG_SEC = 1800.0
_EXPIRY_SEC = 3600.0  # stale entries cleaned after 1 hour


# ---------------------------------------------------------------------------
# Cross-process shared cache (watcher and runner run in DIFFERENT processes
# and used to nag independently — a sticky condition double-pushed Telegram
# every nag interval). The shared state is a small JSON file guarded by the
# same advisory file lock the executors use. Wall-clock time (not monotonic)
# is required so two processes agree on "how long ago was the last push".
# Any file failure degrades silently to the old in-process behavior.
# ---------------------------------------------------------------------------
def _cache_file() -> Path:
    env = os.environ.get("FARB_NOTIFY_CACHE")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1] / "data" / "notify_cache.json"


def _read_shared(path: Path) -> dict[str, tuple[float, str]]:
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw) if raw.strip() else {}
    except FileNotFoundError:
        return {}
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, tuple[float, str]] = {}
    for k, v in data.items():
        if isinstance(v, list) and len(v) == 2 and isinstance(v[0], (int, float)):
            out[str(k)] = (float(v[0]), str(v[1]))
    return out


def _shared_last(key: str) -> tuple[float, str] | None:
    """Latest (ts, body_sig) for the key as OTHER processes see it."""
    path = _cache_file()
    lock_path = path.with_suffix(".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+") as fh:
            lock_exclusive(fh)
            try:
                return _read_shared(path).get(key)
            finally:
                unlock(fh)
    except Exception:
        return None


def _shared_record(entries: dict[str, tuple[float, str]]) -> None:
    """Merge fresh entries into the shared cache, atomically, under lock."""
    path = _cache_file()
    lock_path = path.with_suffix(".lock")
    now = time.time()
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+") as fh:
            lock_exclusive(fh)
            try:
                merged = _read_shared(path)
                merged.update(entries)
                # purge expired so the file stays tiny
                merged = {
                    k: v for k, v in merged.items() if now - v[0] < _EXPIRY_SEC
                }
                tmp = path.with_suffix(".tmp")
                tmp.write_text(json.dumps(merged), encoding="utf-8")
                tmp.replace(path)
            finally:
                unlock(fh)
    except Exception as e:
        # Нельзя ронять отправку из-за кэша: деградируем до in-process
        print(f"[Notify] shared cache write skipped ({e})", file=sys.stderr)


def _now() -> float:
    # Wall clock: общий для процессов. Скачок часов назад лишь задержит
    # очередной nag — это безопаснее, чем расхождение monotonic-часов.
    return time.time()


def _dedup_key(title: str, message: str) -> str:
    """Extract a dedup key: prefer position_id, then base+venue, else title."""
    # Try to extract position_id (pf-XXX format)
    m = re.search(r"(pf-[A-Z]+-[a-z]+-[a-z]+-\d+-[0-9a-f]+)", message)
    if m:
        return m.group(1)
    # Try to extract base+venue
    m = re.search(r"Position\s+\S+\s+(\w+).*?(\w+@\w+)", message)
    if m:
        return f"{title}:{m.group(1)}:{m.group(2)}"
    # Fall back to title
    return title


def _normalize_body(message: str) -> str:
    """Collapse digit runs so ticking numbers (age, qty, retry counts) do not
    defeat dedup: 'nohedge age=305s' and 'nohedge age=605s' are the SAME
    sticky condition; a different error text is a real change."""
    return re.sub(r"\d+(?:\.\d+)?", "#", message)


def clear_notification_cache() -> None:
    """Clear the entire notification dedup cache (memory AND shared file)."""
    with _cache_lock:
        _notification_cache.clear()
    try:
        _cache_file().unlink(missing_ok=True)
    except Exception:
        pass


def send_notification(
    title: str,
    message: str,
    config: dict | None = None,
    dedup_sec: float = _DEFAULT_DEDUP_SEC,
    nag_sec: float = _DEFAULT_NAG_SEC,
) -> bool:
    """Send an urgent notification to the system/user.

    By default this prints an extremely visible warning to stderr.
    If 'telegram_bot_token' and 'telegram_chat_id' are present in config,
    it will attempt to send a message via Telegram.

    Throttling applies to the Telegram path only (stderr is never
    throttled):
      * the same dedup key with a CHANGED normalized body (digits collapse,
        so ticking ages/quantities do not count) always sends immediately —
        escalations are never suppressed;
      * the same key with the SAME normalized body re-sends at most once
        per ``max(dedup_sec, nag_sec)`` — a sticky condition nags instead
        of spamming every dedup window.

    The dedup/nag state is shared ACROSS PROCESSES via a small lock-guarded
    JSON file (``data/notify_cache.json``, override with FARB_NOTIFY_CACHE),
    so the watcher and the runner do not double-push the same sticky
    condition. File failures degrade to the in-process cache silently.
    """
    # --- Always print to stderr (unthrottled) ---
    formatted_msg = (
        f"\n{'=' * 60}\n[URGENT NOTIFY] {title}\n{'-' * 60}\n{message}\n{'=' * 60}\n"
    )
    print(formatted_msg, file=sys.stderr)

    # --- Telegram path (with dedup + nag) ---
    if config and config.get("telegram_bot_token") and config.get("telegram_chat_id"):
        key = _dedup_key(title, message)
        body_sig = _normalize_body(message)
        now = _now()

        with _cache_lock:
            # Purge expired entries
            stale = [
                k for k, v in _notification_cache.items() if now - v[0] >= _EXPIRY_SEC
            ]
            for k in stale:
                del _notification_cache[k]

            # Другой процесс (watcher/runner) мог пушить этот же key недавно —
            # берём самую свежую запись из общей памяти и общего файла
            last = _notification_cache.get(key)
            shared = _shared_last(key)
            if shared is not None and (last is None or shared[0] > last[0]):
                last = shared
                _notification_cache[key] = shared

            # Check dedup: same sticky body → nag window; changed body → send
            if last is not None and last[1] == body_sig:
                last_sent = last[0]
                if (now - last_sent) < max(dedup_sec, nag_sec):
                    print(
                        f"[Notify] Suppressed duplicate Telegram notification "
                        f"(key={key}, {max(dedup_sec, nag_sec) - (now - last_sent):.0f}s "
                        "remaining)",
                        file=sys.stderr,
                    )
                    return True  # suppressed, but not an error

        # Send outside the lock
        bot_token = config["telegram_bot_token"]
        chat_id = config["telegram_chat_id"]
        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"

        payload = json.dumps(
            {
                "chat_id": chat_id,
                "text": f"🚨 {title}\n\n{message}",
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            url, data=payload, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                success = response.status == 200
        except Exception as e:
            print(f"[Notify] Failed to send Telegram message: {e}", file=sys.stderr)
            success = False

        # Update cache on success (memory + shared file for other processes)
        if success:
            with _cache_lock:
                _notification_cache[key] = (_now(), body_sig)
            _shared_record({key: (_now(), body_sig)})

        return success

    return True
