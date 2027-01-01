"""Transactional SQLite persistence layer for the Night-Shift Vault Key Audit service."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any


DDL_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS shift_meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS directives_acked (
        directive_id TEXT PRIMARY KEY,
        acked_wave INTEGER NOT NULL,
        acked_seq INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wave_pages_read (
        wave INTEGER NOT NULL,
        cursor TEXT NOT NULL,
        read_seq INTEGER NOT NULL,
        PRIMARY KEY (wave, cursor)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS archived_waves (
        wave INTEGER PRIMARY KEY,
        archived_seq INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS wave_filings (
        wave INTEGER PRIMARY KEY,
        directive_id TEXT NOT NULL,
        updates_json TEXT NOT NULL,
        cleared_json TEXT NOT NULL,
        zone_summary_json TEXT NOT NULL,
        tickets_json TEXT NOT NULL,
        filed_seq INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_tx (
        tx_id TEXT PRIMARY KEY,
        wave INTEGER NOT NULL,
        committed INTEGER NOT NULL,
        checked INTEGER NOT NULL DEFAULT 0,
        payload_hash TEXT NOT NULL,
        result_json TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recalls_recorded (
        ticket_id TEXT PRIMARY KEY,
        wave INTEGER NOT NULL,
        withdrawn_min INTEGER NOT NULL,
        reason TEXT NOT NULL,
        recorded_seq INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS silent_defects (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        seq INTEGER NOT NULL,
        wave INTEGER NOT NULL,
        code TEXT NOT NULL,
        detail TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS fault_flags (
        flag_key TEXT PRIMARY KEY,
        triggered_seq INTEGER NOT NULL
    )
    """,
)


class VaultLedger:
    """Encapsulates all SQLite state transitions for the vault key audit."""

    def __init__(self, db_file: Path) -> None:
        self.db_file = db_file
        self.db_file.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.db_file.parent, 0o700)
        except OSError:
            pass
        fresh = not self.db_file.exists()
        self.conn = sqlite3.connect(str(self.db_file), isolation_level=None, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if fresh:
            try:
                os.chmod(self.db_file, 0o600)
            except OSError:
                pass
        self._bootstrap()

    def _bootstrap(self) -> None:
        with self.conn:
            for stmt in DDL_STATEMENTS:
                self.conn.execute(stmt)
            defaults = {
                "current_wave": "1",
                "shift_finalized": "0",
                "seq": "0",
                "rules_read": "0",
            }
            for k, v in defaults.items():
                self.conn.execute(
                    "INSERT OR IGNORE INTO shift_meta(k, v) VALUES (?, ?)",
                    (k, v),
                )

    def close(self) -> None:
        self.conn.close()

    def next_seq(self) -> int:
        row = self.conn.execute("SELECT v FROM shift_meta WHERE k = 'seq'").fetchone()
        val = int(row["v"]) + 1
        self.conn.execute("UPDATE shift_meta SET v = ? WHERE k = 'seq'", (str(val),))
        return val

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute("SELECT v FROM shift_meta WHERE k = ?", (key,)).fetchone()
        return row["v"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO shift_meta(k, v) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, value),
        )

    def is_wave_archived(self, wave: int) -> bool:
        row = self.conn.execute("SELECT 1 FROM archived_waves WHERE wave = ?", (wave,)).fetchone()
        return row is not None

    def archive_wave(self, wave: int, seq: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO archived_waves(wave, archived_seq) VALUES (?, ?)",
            (wave, seq),
        )

    def mark_page_read(self, wave: int, cursor: str, seq: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO wave_pages_read(wave, cursor, read_seq) VALUES (?, ?, ?)",
            (wave, cursor, seq),
        )

    def read_cursors_for_wave(self, wave: int) -> set[str]:
        rows = self.conn.execute(
            "SELECT cursor FROM wave_pages_read WHERE wave = ?", (wave,)
        ).fetchall()
        return {r["cursor"] for r in rows}

    def ack_directive(self, directive_id: str, wave: int, seq: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO directives_acked(directive_id, acked_wave, acked_seq) VALUES (?, ?, ?)",
            (directive_id, wave, seq),
        )

    def acked_directives(self) -> set[str]:
        rows = self.conn.execute("SELECT directive_id FROM directives_acked").fetchall()
        return {r["directive_id"] for r in rows}

    def has_flag(self, flag_key: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM fault_flags WHERE flag_key = ?", (flag_key,)
        ).fetchone()
        return row is not None

    def set_flag(self, flag_key: str, seq: int) -> None:
        self.conn.execute(
            "INSERT OR IGNORE INTO fault_flags(flag_key, triggered_seq) VALUES (?, ?)",
            (flag_key, seq),
        )

    def save_pending_tx(
        self,
        tx_id: str,
        wave: int,
        committed: bool,
        payload_hash: str,
        result: dict[str, Any] | None,
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO pending_tx(tx_id, wave, committed, checked, payload_hash, result_json) "
            "VALUES (?, ?, ?, 0, ?, ?)",
            (tx_id, wave, int(committed), payload_hash, json.dumps(result) if result is not None else None),
        )

    def get_pending_tx(self, tx_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM pending_tx WHERE tx_id = ?", (tx_id,)).fetchone()
        if not row:
            return None
        return dict(row)

    def latest_unchecked_tx_for_wave(self, wave: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM pending_tx WHERE wave = ? AND checked = 0 LIMIT 1", (wave,)
        ).fetchone()
        return dict(row) if row else None

    def mark_tx_checked(self, tx_id: str) -> None:
        self.conn.execute("UPDATE pending_tx SET checked = 1 WHERE tx_id = ?", (tx_id,))

    def get_wave_filing(self, wave: int) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM wave_filings WHERE wave = ?", (wave,)).fetchone()
        return dict(row) if row else None

    def save_wave_filing(
        self,
        wave: int,
        directive_id: str,
        updates: dict[str, int],
        cleared: list[str],
        zone_summary: dict[str, Any],
        tickets: dict[str, str],
        seq: int,
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO wave_filings"
            "(wave, directive_id, updates_json, cleared_json, zone_summary_json, tickets_json, filed_seq) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                wave,
                directive_id,
                json.dumps(updates, sort_keys=True),
                json.dumps(sorted(cleared)),
                json.dumps(zone_summary, sort_keys=True),
                json.dumps(tickets, sort_keys=True),
                seq,
            ),
        )

    def save_recall(
        self, ticket_id: str, wave: int, withdrawn_min: int, reason: str, seq: int
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO recalls_recorded(ticket_id, wave, withdrawn_min, reason, recorded_seq) "
            "VALUES (?, ?, ?, ?, ?)",
            (ticket_id, wave, withdrawn_min, reason, seq),
        )

    def all_recalls(self) -> dict[str, int]:
        rows = self.conn.execute("SELECT ticket_id, withdrawn_min FROM recalls_recorded").fetchall()
        return {r["ticket_id"]: int(r["withdrawn_min"]) for r in rows}

    def issued_tickets(self) -> dict[str, int]:
        """Return mapping ticket_id -> wave for all issued tickets."""
        out: dict[str, int] = {}
        for row in self.conn.execute("SELECT wave, tickets_json FROM wave_filings").fetchall():
            tmap = json.loads(row["tickets_json"])
            for tid in tmap.values():
                out[tid] = int(row["wave"])
        return out

    def record_defect(self, seq: int, wave: int, code: str, detail: str) -> None:
        self.conn.execute(
            "INSERT INTO silent_defects(seq, wave, code, detail) VALUES (?, ?, ?, ?)",
            (seq, wave, code, detail),
        )

    def list_defects(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT seq, wave, code, detail FROM silent_defects ORDER BY id"
        ).fetchall()
        return [dict(r) for r in rows]
