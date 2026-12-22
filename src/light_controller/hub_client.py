"""nui-hub client: ships records to the hub, buffering them when it cannot.

The hub (https://github.com/rtanote/nui-hub) stores what happened so Muse and
Claude can answer "what time did the light go off last night?" over MCP. The Pi
is the only writer; it pushes, nothing pulls from it.

Three properties the hub depends on, so do not break them:

- **Every record carries an id the Pi mints, and it is reused on every resend.**
  The hub ignores a second record with the same id, so resending a whole batch
  is safe. That is what makes the outbox below correct rather than a source of
  duplicates.
- **Records are sent oldest first.** The hub decides "the clock was not set when
  this happened" by *receipt* order: a record is flagged when the last heartbeat
  received before it said ntp_synced=false. Sending newest first would mark the
  wrong records.
- **A batch body is at most max_batch_bytes.** The hub answers 413 above that.
  The body is assembled from the exact bytes that were measured, with compact
  separators -- do not hand the dict to requests(json=...), whose ", " and ": "
  would make the real body bigger than what was counted.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import subprocess
import threading
import time as _time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

import requests

from .config import HubConfig

logger = logging.getLogger(__name__)

try:  # pragma: no cover - trivial
    from importlib.metadata import version

    APP_VERSION = version("light-controller")
except Exception:  # pragma: no cover - running from a source checkout
    APP_VERSION = "0.0.0+dev"

# The envelope a batch is wrapped in: b'{"events":[' (11) + b']}' (2)
_ENVELOPE_BYTES = 13

# Compact, so that what is measured is what is sent.
_SEPARATORS = (",", ":")

# How long an answer about the clock is reused. Heartbeats are 5 min apart, but
# turn_off and error records ask too, and those can arrive in bursts.
_NTP_CACHE_SECONDS = 30

# systemd-timesyncd keeps "synchronized" in here while the clock has been set.
_TIMESYNC_DIR = Path("/run/systemd/timesync")

# How long to stop trying after a send fails. Without this, every record waits
# out a connection timeout while the hub is down -- including the one written
# just before the LINE notification, which would arrive that much later. The
# records are not lost meanwhile; they wait in the outbox.
_RETRY_BACKOFF_SECONDS = 60.0

# The hub answers 404 on the command endpoint while nobody has been given the
# power to command (its NUI_COMMAND_TOKEN is unset), which is its default and
# the state it is in today. Asking every minute forever would be noise, so back
# right off -- but keep asking occasionally, so that turning the hub's command
# path on needs nothing done to the Pi.
_COMMANDS_ABSENT_BACKOFF_SECONDS = 600.0


def now_iso(now: Optional[datetime] = None) -> str:
    """ISO 8601 with an offset. The hub rejects a timestamp without one."""
    return (now or datetime.now()).astimezone().isoformat(timespec="seconds")


def dump_event(event: dict[str, Any]) -> str:
    return json.dumps(event, ensure_ascii=False, separators=_SEPARATORS)


class Outbox:
    """Durable FIFO of records waiting to reach the hub.

    SQLite rather than a JSON lines file because a batch is deleted piecewise
    after a partial accept, and because the Pi loses power without warning.
    """

    def __init__(self, path: str | Path):
        self.path = Path(path)
        if str(self.path.parent) not in ("", "."):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        # Records are written from asyncio.to_thread, so they arrive on worker
        # threads -- not the one that opened this. Without check_same_thread
        # the very first record raises, and because the heartbeat task is never
        # awaited the exception is swallowed and the heartbeats simply stop.
        # The lock is then on us: the workers are not the same thread either.
        self._lock = threading.Lock()
        self._db = sqlite3.connect(
            self.path, isolation_level=None, check_same_thread=False
        )
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS pending ("
            "  id TEXT PRIMARY KEY,"
            "  queued_at TEXT NOT NULL,"
            "  payload TEXT NOT NULL"
            ")"
        )

    def add(self, event: dict[str, Any]) -> None:
        with self._lock:
            self._db.execute(
                "INSERT OR IGNORE INTO pending (id, queued_at, payload) VALUES (?, ?, ?)",
                (event["id"], now_iso(), dump_event(event)),
            )

    def count(self) -> int:
        with self._lock:
            return int(self._db.execute("SELECT COUNT(*) FROM pending").fetchone()[0])

    def take(self, max_bytes: int) -> list[tuple[str, str, int]]:
        """Oldest-first run of records whose batch body fits in max_bytes.

        Returns (id, payload_json, byte_size). A single returned record whose own
        size does not fit is the signal for the caller to drop it -- otherwise it
        would block everything queued behind it forever.
        """
        with self._lock:
            rows = self._db.execute(
                "SELECT id, payload FROM pending ORDER BY rowid LIMIT 5000"
            ).fetchall()
        batch: list[tuple[str, str, int]] = []
        total = _ENVELOPE_BYTES
        for row_id, payload in rows:
            size = len(payload.encode("utf-8"))
            addition = size + (1 if batch else 0)  # +1 for the comma
            if total + addition > max_bytes:
                if not batch:
                    return [(row_id, payload, size)]
                break
            total += addition
            batch.append((row_id, payload, size))
        return batch

    def delete(self, ids: Iterable[str]) -> None:
        rows = [(i,) for i in ids]
        if not rows:
            return
        with self._lock:
            self._db.executemany("DELETE FROM pending WHERE id = ?", rows)

    def close(self) -> None:
        with self._lock:
            self._db.close()


class HubClient:
    """Records events and gets them to the hub, eventually."""

    def __init__(
        self,
        config: HubConfig,
        outbox: Optional[Outbox] = None,
        retry_backoff: float = _RETRY_BACKOFF_SECONDS,
    ):
        self.config = config
        self.retry_backoff = retry_backoff
        self._retry_after = 0.0
        self._command_retry_after = 0.0
        self._ntp_cache: Optional[tuple[float, bool]] = None
        self._warned_no_timedatectl = False
        self._warned_unauthorized = False
        self._warned_no_commands = False

        # Nothing here may stop the light from being turned off. Keeping the
        # record is the secondary job: if the outbox cannot even be opened (the
        # usual cause being an outbox path under /var/lib without the service
        # unit that creates it), say so and carry on without recording.
        self.outbox: Optional[Outbox] = outbox
        if self.outbox is None and config.enabled:
            try:
                self.outbox = Outbox(config.outbox)
            except Exception:
                logger.exception(
                    "Cannot open the outbox at %s; records will not be kept. "
                    "The light still gets turned off.",
                    config.outbox,
                )

    # --- clock -----------------------------------------------------------

    def ntp_synced(self, monotonic: Optional[float] = None) -> bool:
        """Whether the system clock has been set by NTP.

        The Pi Zero W has no RTC, so after a boot without a network it runs on a
        clock that is simply wrong -- and the whole point of these records is
        *what time* the light went off. The hub flags records taken while this is
        false instead of quietly storing a wrong time.
        """
        mono = _time.monotonic() if monotonic is None else monotonic
        if self._ntp_cache is not None and mono - self._ntp_cache[0] < _NTP_CACHE_SECONDS:
            return self._ntp_cache[1]
        synced = self._read_ntp_synced()
        self._ntp_cache = (mono, synced)
        return synced

    def _read_ntp_synced(self) -> bool:
        # systemd-timesyncd keeps this file present exactly while the clock has
        # been set, so reading it costs nothing. Asking timedatectl instead
        # forks a process and goes over D-Bus, which on the Pi Zero W (one
        # ARMv6 core, shared with whats-spinning) outran the timeout -- and a
        # timeout used to be reported as "the clock is fine", which is the one
        # answer that must never be guessed.
        if _TIMESYNC_DIR.is_dir():
            return (_TIMESYNC_DIR / "synchronized").exists()

        try:
            out = subprocess.run(
                ["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            return out.stdout.strip() == "yes"
        except subprocess.TimeoutExpired:
            # Say nothing new rather than claim the clock is fine.
            last = self._ntp_cache[1] if self._ntp_cache is not None else True
            logger.warning("timedatectl timed out; reusing ntp_synced=%s", last)
            return last
        except (OSError, subprocess.SubprocessError):
            # Not systemd at all (a Mac during development).
            if not self._warned_no_timedatectl:
                logger.warning("timedatectl unavailable; reporting ntp_synced=true")
                self._warned_no_timedatectl = True
            return True

    # --- recording ---------------------------------------------------------

    def record(
        self, type_: str, now: Optional[datetime] = None, **fields: Any
    ) -> Optional[str]:
        """Queue one record and try to ship what is queued. Returns its id.

        Never raises: a record that cannot be kept is worth a log line, not a
        turn-off that does not happen.
        """
        if not self.config.enabled or self.outbox is None:
            return None
        try:
            event: dict[str, Any] = {
                "id": str(uuid.uuid4()),
                "type": type_,
                "ts": now_iso(now),
            }
            event.update(fields)
            # The hub takes ntp_synced on any record and prefers it over the
            # last heartbeat, which is what gets records right in the minutes
            # after a boot, before the first heartbeat has gone out.
            event.setdefault("ntp_synced", self.ntp_synced())
            if type_ == "heartbeat":
                event.setdefault("app_version", APP_VERSION)
            self.outbox.add(event)
        except Exception:
            logger.exception("Could not queue a %s record", type_)
            return None
        self.flush()
        return event["id"]

    # --- shipping ----------------------------------------------------------

    def flush(self) -> bool:
        """Send queued records oldest first. True if the outbox is now empty.

        Never raises, for the same reason record() does not.
        """
        if not self.config.enabled or self.outbox is None:
            return True
        if _time.monotonic() < self._retry_after:
            return False
        try:
            return self._flush()
        except Exception:
            logger.exception("Could not ship records to the hub")
            self._hold_off()
            return False

    def _flush(self) -> bool:
        while True:
            batch = self.outbox.take(self.config.max_batch_bytes)
            if not batch:
                return True
            if (
                len(batch) == 1
                and batch[0][2] + _ENVELOPE_BYTES > self.config.max_batch_bytes
            ):
                row_id, payload, size = batch[0]
                logger.error(
                    "Dropping record %s (%s): %d bytes exceeds the %d byte limit",
                    row_id,
                    _type_of(payload),
                    size,
                    self.config.max_batch_bytes,
                )
                self.outbox.delete([row_id])
                continue
            if not self._send(batch):
                return False

    def _send(self, batch: list[tuple[str, str, int]]) -> bool:
        ids = [row_id for row_id, _, _ in batch]
        # Assembled from the measured bytes, so the body is exactly as big as
        # take() counted (see the module docstring).
        body = b'{"events":[' + b",".join(p.encode("utf-8") for _, p, _ in batch) + b"]}"
        try:
            response = requests.post(
                self.config.url.rstrip("/") + "/ingest",
                headers={
                    "Authorization": "Bearer " + self.config.ingest_token,
                    "Content-Type": "application/json",
                },
                data=body,
                timeout=self.config.timeout,
            )
        except requests.RequestException as e:
            logger.info(
                "Hub unreachable (%s); %d record(s) stay queued", e, self.outbox.count()
            )
            self._hold_off()
            return False

        if response.status_code == 200:
            self.outbox.delete(ids)
            self._retry_after = 0.0
            self._warned_unauthorized = False
            logger.info("Sent %d record(s) to the hub (%d bytes)", len(ids), len(body))
            return True

        if response.status_code == 400:
            # The hub stores the good ones and tells us which were bad. A bad one
            # will never be accepted, so dropping the batch is right: keeping it
            # would block every later record behind a poison pill.
            logger.error(
                "Hub rejected part of a batch of %d: %s", len(ids), response.text[:500]
            )
            self.outbox.delete(ids)
            return True

        if response.status_code == 404:
            # Missing or wrong token (the hub will not say which, by design), or
            # the wrong path. Keep everything; this needs a human.
            if not self._warned_unauthorized:
                logger.error(
                    "Hub returned 404 -- check hub.url and hub.ingest_token. "
                    "%d record(s) stay queued",
                    self.outbox.count(),
                )
                self._warned_unauthorized = True
            self._hold_off()
            return False

        logger.warning(
            "Hub returned %d; %d record(s) stay queued",
            response.status_code,
            self.outbox.count(),
        )
        self._hold_off()
        return False

    # --- asking for something to do ------------------------------------------

    def fetch_command(self) -> Optional[dict[str, Any]]:
        """The one thing the hub has been asked to have us do, or None.

        A command is handed over once and never again, so whatever comes back
        here is ours to carry out -- or to drop on the floor, in which case
        nobody turns the light off. Never raises.
        """
        if not self.config.enabled:
            return None
        if _time.monotonic() < self._command_retry_after:
            return None
        try:
            response = requests.get(
                self.config.url.rstrip("/") + "/commands/next",
                headers={"Authorization": "Bearer " + self.config.ingest_token},
                timeout=self.config.timeout,
            )
        except requests.RequestException as e:
            logger.info("Could not ask the hub for a command (%s)", e)
            self._command_retry_after = _time.monotonic() + self.retry_backoff
            return None
        except Exception:
            logger.exception("Could not ask the hub for a command")
            self._command_retry_after = _time.monotonic() + self.retry_backoff
            return None

        if response.status_code == 200:
            self._warned_no_commands = False
            try:
                return response.json().get("command")
            except ValueError:
                logger.error("The hub answered the command endpoint with no JSON")
                return None

        if response.status_code == 404:
            # Either the hub has no command path at all (its default), or the
            # token is wrong. It does not say which, by design.
            if not self._warned_no_commands:
                logger.info(
                    "The hub has no command endpoint (or will not take this token); "
                    "asking again every %d min",
                    int(_COMMANDS_ABSENT_BACKOFF_SECONDS // 60),
                )
                self._warned_no_commands = True
            self._command_retry_after = (
                _time.monotonic() + _COMMANDS_ABSENT_BACKOFF_SECONDS
            )
            return None

        logger.warning("The hub answered %d when asked for a command", response.status_code)
        self._command_retry_after = _time.monotonic() + self.retry_backoff
        return None

    def _hold_off(self) -> None:
        self._retry_after = _time.monotonic() + self.retry_backoff

    def close(self) -> None:
        if self.outbox is not None:
            self.outbox.close()


def _type_of(payload: str) -> str:
    try:
        return str(json.loads(payload).get("type"))
    except ValueError:  # pragma: no cover - the outbox only holds what we wrote
        return "?"
