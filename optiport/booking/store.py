"""SQLite persistence: Stage 2 fare feedback/calibration, Stage 3 bookings + audit log."""

from __future__ import annotations

import json
import sqlite3
import statistics
import threading
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS feedback (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  provider TEXT NOT NULL, product TEXT NOT NULL, city TEXT NOT NULL,
  estimate INTEGER NOT NULL, actual INTEGER NOT NULL,
  wait_min REAL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bookings (
  id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE,
  option_json TEXT NOT NULL, channel TEXT NOT NULL, state TEXT NOT NULL,
  provider_ref TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  booking_id TEXT, event TEXT NOT NULL, detail TEXT, at TEXT NOT NULL
);
"""

MIN_SAMPLES = 3
CLAMP = (0.7, 1.5)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path: str = ":memory:"):
        self._lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)

    # ------------------------------------------------------------ feedback
    def add_feedback(self, provider: str, product: str, city: str, estimate: int, actual: int, wait_min: float | None = None) -> None:
        with self._lock, self.db:
            self.db.execute(
                "INSERT INTO feedback(provider, product, city, estimate, actual, wait_min, created_at) VALUES (?,?,?,?,?,?,?)",
                (provider, product, city, estimate, actual, wait_min, _now()),
            )

    def calibration(self, provider: str, city: str) -> float:
        """Median actual/estimate ratio for the provider in this city (last 200 trips)."""
        with self._lock:
            rows = self.db.execute(
                "SELECT estimate, actual FROM feedback WHERE provider=? AND city=? AND estimate>0 ORDER BY id DESC LIMIT 200",
                (provider, city),
            ).fetchall()
        if len(rows) < MIN_SAMPLES:
            return 1.0
        ratio = statistics.median(r["actual"] / r["estimate"] for r in rows)
        return round(min(max(ratio, CLAMP[0]), CLAMP[1]), 3)

    # ------------------------------------------------------------ bookings
    def booking_by_key(self, key: str) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT * FROM bookings WHERE idempotency_key=?", (key,)).fetchone()
        return dict(r) if r else None

    def get_booking(self, booking_id: str) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT * FROM bookings WHERE id=?", (booking_id,)).fetchone()
        return dict(r) if r else None

    def booking_by_provider_ref(self, ref: str) -> dict | None:
        with self._lock:
            r = self.db.execute("SELECT * FROM bookings WHERE provider_ref=?", (ref,)).fetchone()
        return dict(r) if r else None

    def create_booking(self, booking_id: str, key: str, option: dict, channel: str, state: str) -> None:
        now = _now()
        with self._lock, self.db:
            self.db.execute(
                "INSERT INTO bookings(id, idempotency_key, option_json, channel, state, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
                (booking_id, key, json.dumps(option, default=str), channel, state, now, now),
            )
        self.audit(booking_id, "created", {"state": state, "channel": channel})

    def set_state(self, booking_id: str, state: str, provider_ref: str | None = None) -> None:
        with self._lock, self.db:
            self.db.execute(
                "UPDATE bookings SET state=?, provider_ref=COALESCE(?, provider_ref), updated_at=? WHERE id=?",
                (state, provider_ref, _now(), booking_id),
            )
        self.audit(booking_id, "state", {"state": state, "provider_ref": provider_ref})

    def audit(self, booking_id: str | None, event: str, detail: dict) -> None:
        with self._lock, self.db:
            self.db.execute(
                "INSERT INTO audit_log(booking_id, event, detail, at) VALUES (?,?,?,?)",
                (booking_id, event, json.dumps(detail, default=str), _now()),
            )

    def audit_trail(self, booking_id: str) -> list[dict]:
        with self._lock:
            rows = self.db.execute("SELECT event, detail, at FROM audit_log WHERE booking_id=? ORDER BY id", (booking_id,)).fetchall()
        return [{"event": r["event"], "detail": json.loads(r["detail"]), "at": r["at"]} for r in rows]
