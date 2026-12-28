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

CREATE TABLE IF NOT EXISTS waitlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_name TEXT NOT NULL,
    phone TEXT NOT NULL,
    service TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    day TEXT NOT NULL,             -- YYYY-MM-DD
    earliest TEXT,                 -- HH:MM or NULL for any time
    latest TEXT,                   -- HH:MM or NULL
    language TEXT,
    status TEXT NOT NULL DEFAULT 'waiting',   -- waiting | booked | removed
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    waitlist_id INTEGER NOT NULL,
    slot_start TEXT NOT NULL,      -- the freed slot, local ISO time
    slot_minutes INTEGER NOT NULL, -- length of the freed gap
    status TEXT NOT NULL DEFAULT 'calling',  -- calling | accepted | declined | no_answer | taken | failed
    call_sid TEXT,
    booking_ref TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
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
            for column in ("cancelled_at TEXT", "reminder_status TEXT", "reminder_at TEXT"):  # added after the first release
                try:
                    self._conn.execute(f"ALTER TABLE bookings ADD COLUMN {column}")
                except sqlite3.OperationalError:
                    pass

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

    def exclusive(self):
        """Hold the calendar for a change that takes several steps (e.g. moving a booking)."""
        return self._lock

    def last_name_for_phone(self, phone: str) -> str | None:
        rows = self._query(
            "SELECT customer_name FROM bookings WHERE phone=? ORDER BY created_at DESC LIMIT 1", (phone,)
        )
        return rows[0]["customer_name"] if rows else None

    def last_booking_for_phone(self, phone: str) -> dict | None:
        rows = self._query("SELECT * FROM bookings WHERE phone=? ORDER BY created_at DESC LIMIT 1", (phone,))
        return rows[0] if rows else None

    def get_booking(self, ref: str) -> dict | None:
        rows = self._query("SELECT * FROM bookings WHERE ref=?", (ref,))
        return rows[0] if rows else None

    def cancel_booking(self, ref: str) -> bool:
        with self._tx() as conn:
            cur = conn.execute("UPDATE bookings SET status='cancelled', cancelled_at=? WHERE ref=? AND status='booked'",
                               (self._now(), ref))
            return cur.rowcount == 1

    def set_reminder(self, ref: str, status: str, *, only_if: tuple[str | None, ...] | None = None) -> bool:
        """Record the reminder state of a booking. With only_if, change it only from one of those states."""
        with self._tx() as conn:
            row = conn.execute("SELECT reminder_status FROM bookings WHERE ref=?", (ref,)).fetchone()
            if not row or (only_if is not None and row["reminder_status"] not in only_if):
                return False
            conn.execute("UPDATE bookings SET reminder_status=?, reminder_at=? WHERE ref=?", (status, self._now(), ref))
            return True

    def due_reminders(self, day: str) -> list[dict]:
        """Active bookings on `day` that have not been reminded yet."""
        return self._query(
            "SELECT * FROM bookings WHERE status='booked' AND reminder_status IS NULL AND substr(start, 1, 10)=? ORDER BY start",
            (day,))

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

    # --- waitlist and offers -----------------------------------------------

    def add_waitlist(self, *, customer_name: str, phone: str, service: str, minutes: int, day: str,
                     earliest: str | None, latest: str | None, language: str | None) -> dict:
        with self._tx() as conn:
            # One entry per person, service and day: a repeat request just updates the time window.
            row = conn.execute(
                "SELECT id FROM waitlist WHERE phone=? AND service=? AND day=? AND status='waiting'",
                (phone, service, day)).fetchone()
            if row:
                conn.execute("UPDATE waitlist SET customer_name=?, earliest=?, latest=?, language=? WHERE id=?",
                             (customer_name, earliest, latest, language, row["id"]))
                wid = row["id"]
            else:
                wid = conn.execute(
                    "INSERT INTO waitlist (customer_name, phone, service, minutes, day, earliest, latest, language, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (customer_name, phone, service, minutes, day, earliest, latest, language, self._now())).lastrowid
            return dict(conn.execute("SELECT * FROM waitlist WHERE id=?", (wid,)).fetchone())

    def waiting_on_day(self, day: str) -> list[dict]:
        return self._query("SELECT * FROM waitlist WHERE status='waiting' AND day=? ORDER BY id", (day,))

    def get_waitlist(self, wid: int) -> dict | None:
        rows = self._query("SELECT * FROM waitlist WHERE id=?", (wid,))
        return rows[0] if rows else None

    def set_waitlist_status(self, wid: int, status: str) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE waitlist SET status=? WHERE id=?", (status, wid))

    def recent_waitlist(self, limit: int = 50) -> list[dict]:
        return self._query("SELECT * FROM waitlist ORDER BY id DESC LIMIT ?", (limit,))

    def create_offer(self, *, waitlist_id: int, slot_start: str, slot_minutes: int) -> dict:
        with self._tx() as conn:
            now = self._now()
            oid = conn.execute(
                "INSERT INTO offers (waitlist_id, slot_start, slot_minutes, created_at, updated_at) VALUES (?,?,?,?,?)",
                (waitlist_id, slot_start, slot_minutes, now, now)).lastrowid
            return dict(conn.execute("SELECT * FROM offers WHERE id=?", (oid,)).fetchone())

    def get_offer(self, oid: int) -> dict | None:
        rows = self._query("SELECT * FROM offers WHERE id=?", (oid,))
        return rows[0] if rows else None

    def finish_offer(self, oid: int, status: str, *, booking_ref: str | None = None,
                     only_if: str | None = "calling") -> bool:
        """Move an offer to a final status. Returns False if it had already moved on."""
        with self._tx() as conn:
            sql = "UPDATE offers SET status=?, booking_ref=COALESCE(?, booking_ref), updated_at=? WHERE id=?"
            args: tuple = (status, booking_ref, self._now(), oid)
            if only_if:
                sql += " AND status=?"
                args += (only_if,)
            return conn.execute(sql, args).rowcount == 1

    def set_offer_call(self, oid: int, call_sid: str) -> None:
        with self._tx() as conn:
            conn.execute("UPDATE offers SET call_sid=? WHERE id=?", (call_sid, oid))

    def offers_for_slot(self, slot_start: str) -> list[dict]:
        return self._query("SELECT * FROM offers WHERE slot_start=? ORDER BY id", (slot_start,))

    def recent_offers(self, limit: int = 30) -> list[dict]:
        return self._query(
            "SELECT o.*, w.customer_name, w.phone, w.service FROM offers o JOIN waitlist w ON w.id=o.waitlist_id"
            " ORDER BY o.id DESC LIMIT ?", (limit,))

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
