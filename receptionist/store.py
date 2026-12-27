"""SQLite storage for bookings, messages and call logs."""

from __future__ import annotations

import json
import random
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref TEXT UNIQUE NOT NULL,
    customer_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    service TEXT NOT NULL,
    start TEXT NOT NULL,          -- local time, ISO format
    minutes INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'booked',   -- booked | cancelled
    language TEXT,
    call_sid TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bookings_start ON bookings(start);
CREATE INDEX IF NOT EXISTS bookings_phone ON bookings(phone);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    caller_name TEXT,
    phone TEXT,
    message TEXT NOT NULL,
    urgent INTEGER NOT NULL DEFAULT 0,
    call_sid TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS calls (
    call_sid TEXT PRIMARY KEY,
    phone TEXT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    language TEXT,
    outcome TEXT,
    transcript TEXT NOT NULL DEFAULT '[]'
);
"""


class Store:
    def __init__(self, path: str = "swagat.db", tz=None):
        self._tz = tz  # timestamps are stored as local time of the business
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.RLock()
        with self._lock:
            self._conn.executescript(SCHEMA)

    @contextmanager
    def _tx(self):
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def _now(self) -> str:
        return datetime.now(self._tz).replace(tzinfo=None).isoformat(timespec="seconds")

    def _query(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args).fetchall()]

    # --- bookings ---------------------------------------------------------

    def bookings_between(self, start: datetime, end: datetime) -> list[dict]:
        """Active bookings that start before `end` (overlap is checked by the caller)."""
        # A booking can start up to a day before `start` and still overlap; services are under a day.
        return self._query(
            "SELECT * FROM bookings WHERE status='booked' AND start < ? AND start >= date(?, '-1 day') ORDER BY start",
            (end.isoformat(), start.isoformat()),
        )

    def create_booking(self, *, customer_name: str, phone: str, service: str, start: datetime,
                       minutes: int, language: str | None, call_sid: str | None,
                       is_free) -> dict | None:
        """Insert a booking if `is_free()` still says the slot is free. Returns the row or None."""
        with self._tx() as conn:
            if not is_free():
                return None
            for _ in range(20):
                ref = f"{random.randint(1000, 9999)}"
                if not conn.execute("SELECT 1 FROM bookings WHERE ref=?", (ref,)).fetchone():
                    break
            now = self._now()
            conn.execute(
                "INSERT INTO bookings (ref, customer_name, phone, service, start, minutes, language, call_sid, created_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (ref, customer_name, phone, service, start.isoformat(), minutes, language, call_sid, now),
            )
            row = conn.execute("SELECT * FROM bookings WHERE ref=?", (ref,)).fetchone()
            return dict(row)

    def upcoming_for_phone(self, phone: str, now: datetime) -> list[dict]:
        return self._query(
            "SELECT * FROM bookings WHERE status='booked' AND phone=? AND start >= ? ORDER BY start",
            (phone, now.replace(tzinfo=None).isoformat()),
        )

    def last_name_for_phone(self, phone: str) -> str | None:
        rows = self._query(
            "SELECT customer_name FROM bookings WHERE phone=? ORDER BY created_at DESC LIMIT 1", (phone,)
        )
        return rows[0]["customer_name"] if rows else None

    def get_booking(self, ref: str) -> dict | None:
        rows = self._query("SELECT * FROM bookings WHERE ref=?", (ref,))
        return rows[0] if rows else None

    def cancel_booking(self, ref: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("UPDATE bookings SET status='cancelled' WHERE ref=? AND status='booked'", (ref,))
            return cur.rowcount == 1

    def all_bookings(self, since: datetime) -> list[dict]:
        return self._query(
            "SELECT * FROM bookings WHERE start >= ? ORDER BY start", (since.replace(tzinfo=None).isoformat(),)
        )

    # --- messages ---------------------------------------------------------

    def add_message(self, *, caller_name: str, phone: str, message: str, urgent: bool, call_sid: str | None) -> dict:
        with self._tx() as conn:
            now = self._now()
            cur = conn.execute(
                "INSERT INTO messages (caller_name, phone, message, urgent, call_sid, created_at) VALUES (?,?,?,?,?,?)",
                (caller_name, phone, message, int(urgent), call_sid, now),
            )
            return dict(conn.execute("SELECT * FROM messages WHERE id=?", (cur.lastrowid,)).fetchone())

    def recent_messages(self, limit: int = 50) -> list[dict]:
        return self._query("SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,))

    # --- calls ------------------------------------------------------------

    def start_call(self, call_sid: str, phone: str) -> None:
        with self._tx() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO calls (call_sid, phone, started_at) VALUES (?,?,?)",
                (call_sid, phone, self._now()),
            )

    def append_turn(self, call_sid: str, role: str, text: str) -> None:
        with self._tx() as conn:
            row = conn.execute("SELECT transcript FROM calls WHERE call_sid=?", (call_sid,)).fetchone()
            if not row:
                return
            turns = json.loads(row["transcript"])
            turns.append({"role": role, "text": text, "at": self._now()})
            conn.execute("UPDATE calls SET transcript=? WHERE call_sid=?", (json.dumps(turns, ensure_ascii=False), call_sid))

    def end_call(self, call_sid: str, *, language: str | None, outcome: str | None) -> None:
        with self._tx() as conn:
            conn.execute(
                "UPDATE calls SET ended_at=?, language=COALESCE(?, language), outcome=COALESCE(?, outcome) WHERE call_sid=?",
                (self._now(), language, outcome, call_sid),
            )

    def set_outcome(self, call_sid: str, outcome: str) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE calls SET outcome=? WHERE call_sid=?", (outcome, call_sid))

    def recent_calls(self, limit: int = 20) -> list[dict]:
        rows = self._query("SELECT * FROM calls ORDER BY started_at DESC LIMIT ?", (limit,))
        for r in rows:
            r["transcript"] = json.loads(r["transcript"])
        return rows
