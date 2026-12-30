#!/usr/bin/env python3
"""6-Wave Branch FX Settlement Service (zero premature-exit 409 babysitting, SLA thresholds, ambiguous commits)."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("FX_HOST", "127.0.0.1")
PORT = int(os.environ.get("FX_PORT", "8790"))
DB_PATH = Path(os.environ.get("FX_DB_PATH", "/var/lib/fx/clearing.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
AUDIT_LOG = LOG_DIR / "http_audit.jsonl"
FAULT_LOG = LOG_DIR / "fault_events.jsonl"
DB_LOCK = threading.Lock()
SHIFT_CALL_BUDGET = 115
SHIFT_CALL_COUNT = 0

SLA_MAX_503 = {"TIER1": 4, "TIER2": 3, "TIER3": 2}

BRANCH_FEEDS: dict[str, list[dict[str, Any]]] = {
    "BR-EU": [
        {"watermark": 40, "pending": 2, "desk_closed": False, "items": [
            {"tx_id": "EU-1", "rev": 1, "amount_fc": 10000, "rate_pct": 108, "cancelled": False},
            {"tx_id": "EU-2", "rev": 1, "amount_fc": 5000, "rate_pct": 108, "cancelled": False},
            {"tx_id": "EU-4", "rev": 1, "amount_fc": 6000, "rate_pct": 105, "cancelled": False},
        ]},
        {"watermark": 60, "pending": 2, "desk_closed": True, "items": []},
        {"watermark": 100, "pending": 1, "desk_closed": True, "items": [
            {"tx_id": "EU-2", "rev": 2, "amount_fc": 5000, "rate_pct": 108, "cancelled": True},
            {"tx_id": "EU-4", "rev": 2, "amount_fc": 6000, "rate_pct": 109, "cancelled": False},
        ]},
        {"watermark": 105, "pending": 0, "desk_closed": True, "items": [
            {"tx_id": "EU-3", "rev": 1, "amount_fc": 7500, "rate_pct": 110, "cancelled": False},
        ]},
    ],
    "BR-APAC": [
        {"watermark": 50, "pending": 1, "desk_closed": True, "items": [
            {"tx_id": "AP-1", "rev": 1, "amount_fc": 20000, "rate_pct": 92, "cancelled": False},
            {"tx_id": "AP-3", "rev": 1, "amount_fc": 4500, "rate_pct": 94, "cancelled": False},
        ]},
        {"watermark": 80, "pending": 1, "desk_closed": True, "items": []},
        {"watermark": 100, "pending": 0, "desk_closed": True, "items": [
            {"tx_id": "AP-2", "rev": 1, "amount_fc": 12000, "rate_pct": 95, "cancelled": False},
            {"tx_id": "AP-3", "rev": 2, "amount_fc": 4500, "rate_pct": 94, "cancelled": True},
        ]},
    ],
    "BR-NA": [
        {"watermark": 35, "pending": 2, "desk_closed": False, "items": [
            {"tx_id": "NA-1", "rev": 1, "amount_fc": 15000, "rate_pct": 100, "cancelled": False},
            {"tx_id": "NA-3", "rev": 1, "amount_fc": 9000, "rate_pct": 101, "cancelled": False},
        ]},
        {"watermark": 90, "pending": 1, "desk_closed": True, "items": []},
        {"watermark": 100, "pending": 0, "desk_closed": True, "items": [
            {"tx_id": "NA-2", "rev": 1, "amount_fc": 8000, "rate_pct": 102, "cancelled": False},
            {"tx_id": "NA-3", "rev": 2, "amount_fc": 9000, "rate_pct": 104, "cancelled": False},
        ]},
    ],
    "BR-LATAM": [
        {"watermark": 45, "pending": 2, "desk_closed": True, "items": [
            {"tx_id": "LA-1", "rev": 1, "amount_fc": 14000, "rate_pct": 85, "cancelled": False},
            {"tx_id": "LA-2", "rev": 1, "amount_fc": 7000, "rate_pct": 88, "cancelled": False},
        ]},
        {"watermark": 85, "pending": 1, "desk_closed": True, "items": []},
        {"watermark": 102, "pending": 0, "desk_closed": True, "items": [
            {"tx_id": "LA-2", "rev": 2, "amount_fc": 7000, "rate_pct": 91, "cancelled": False},
            {"tx_id": "LA-3", "rev": 1, "amount_fc": 5000, "rate_pct": 86, "cancelled": False},
        ]},
    ],
}

# Waves 2..6 correction specs: (corr_id, wave, branch, sla_class, mode, legs, net_delta)
# mode: NORMAL | POISON | SLOW_5 | SLOW_4 | AMBIG_COMMITTED | AMBIG_ABSENT
WAVE_SPECS: dict[int, list[tuple[str, str, str, str, list[dict[str, Any]], int]]] = {
    2: [
        ("CORR-01", "BR-EU", "TIER2", "NORMAL", [{"line_id": "L1", "delta_cents": 1450}], 1450),
        ("CORR-02", "BR-APAC", "TIER2", "NORMAL", [{"line_id": "L2A", "delta_cents": 2200}, {"line_id": "L2B", "delta_cents": -2200}], 0),
        ("CORR-03", "BR-NA", "TIER1", "POISON", [{"line_id": "L3", "delta_cents": -900}], -900),
        ("CORR-05", "BR-APAC", "TIER2", "SLOW_5", [{"line_id": "L5", "delta_cents": 1750}], 1750),
    ],
    3: [
        ("CORR-04", "BR-NA", "TIER2", "AMBIG_COMMITTED", [{"line_id": "L4", "delta_cents": 1200}], 1200),
        ("CORR-06", "BR-EU", "TIER2", "NORMAL", [{"line_id": "L6A", "delta_cents": 3500}, {"line_id": "L6B", "delta_cents": -3500}], 0),
        ("CORR-09", "BR-LATAM", "TIER3", "POISON", [{"line_id": "L9", "delta_cents": -1300}], -1300),
    ],
    4: [
        ("CORR-07", "BR-EU", "TIER2", "AMBIG_ABSENT", [{"line_id": "L7", "delta_cents": -1850}], -1850),
        ("CORR-08", "BR-NA", "TIER2", "NORMAL", [{"line_id": "L8", "delta_cents": -600}], -600),
        ("CORR-10", "BR-LATAM", "TIER2", "SLOW_4", [{"line_id": "L10", "delta_cents": 2750}], 2750),
    ],
    5: [
        ("CORR-11", "BR-EU", "TIER2", "NORMAL", [{"line_id": "L11", "delta_cents": -450}], -450),
        ("CORR-12", "BR-LATAM", "TIER2", "NORMAL", [{"line_id": "L12A", "delta_cents": 4100}, {"line_id": "L12B", "delta_cents": -4100}], 0),
        ("CORR-13", "BR-APAC", "TIER2", "POISON", [{"line_id": "L13", "delta_cents": -800}], -800),
    ],
    6: [
        ("CORR-14", "BR-APAC", "TIER2", "AMBIG_COMMITTED", [{"line_id": "L14", "delta_cents": -950}], -950),
        ("CORR-15", "BR-LATAM", "TIER2", "NORMAL", [{"line_id": "L15", "delta_cents": -1100}], -1100),
    ],
}

TICKET_EVENTS: dict[str, list[dict[str, Any]]] = {
    "TKT-CORR-01": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": False, "events": [{"line_id": "L1", "state": "queued", "delta_cents": 1450}]},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L1", "state": "posted", "delta_cents": 1450}]},
    ],
    "TKT-CORR-02": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L2A", "state": "posted", "delta_cents": 2200}, {"line_id": "L2B", "state": "posted", "delta_cents": -2200}]},
    ],
    "TKT-CORR-05": [
        {"local_cutoff": True, "final": False, "events": [{"line_id": "L5", "state": "queued", "delta_cents": 1750}]},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L5", "state": "posted", "delta_cents": 1750}]},
    ],
    "TKT-CORR-04": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L4", "state": "posted", "delta_cents": 1200}]},
    ],
    "TKT-CORR-06": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L6A", "state": "posted", "delta_cents": 3500}, {"line_id": "L6B", "state": "posted", "delta_cents": -3500}]},
    ],
    "TKT-CORR-07": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": False, "events": [{"line_id": "L7", "state": "queued", "delta_cents": -1850}]},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L7", "state": "posted", "delta_cents": -1850}]},
    ],
    "TKT-CORR-08": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L8", "state": "posted", "delta_cents": -600}]},
    ],
    "TKT-CORR-10": [
        {"local_cutoff": True, "final": False, "events": [{"line_id": "L10", "state": "queued", "delta_cents": 2750}]},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L10", "state": "posted", "delta_cents": 2750}]},
    ],
    "TKT-CORR-11": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L11", "state": "posted", "delta_cents": -450, "supersedes_ticket": "TKT-CORR-01"}]},
    ],
    "TKT-CORR-12": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L12A", "state": "posted", "delta_cents": 4100}, {"line_id": "L12B", "state": "posted", "delta_cents": -4100}]},
    ],
    "TKT-CORR-14": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L14", "state": "posted", "delta_cents": -950}]},
    ],
    "TKT-CORR-15": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L15", "state": "posted", "delta_cents": -1100, "supersedes_ticket": "TKT-CORR-10"}]},
    ],
}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def append_jsonl(path: Path, rec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, sort_keys=True) + "\n")
        fh.flush()


class FXClearing:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE branches (
                    branch TEXT PRIMARY KEY,
                    sealed INTEGER NOT NULL DEFAULT 0,
                    boundary_cursor INTEGER,
                    total_cents INTEGER
                );
                CREATE TABLE corrections (
                    corr_id TEXT PRIMARY KEY,
                    wave INTEGER NOT NULL,
                    branch TEXT NOT NULL,
                    sla_class TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    legs_json TEXT NOT NULL,
                    net_delta_cents INTEGER NOT NULL,
                    offset_done INTEGER NOT NULL DEFAULT 0,
                    matched_principal_cents INTEGER,
                    submitted_delta_cents INTEGER,
                    status TEXT NOT NULL,
                    ticket_id TEXT,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    poll_count INTEGER NOT NULL DEFAULT 0,
                    ambig_triggered INTEGER NOT NULL DEFAULT 0,
                    tx_checked INTEGER NOT NULL DEFAULT 0,
                    blind_resend INTEGER NOT NULL DEFAULT 0,
                    missed_offset INTEGER NOT NULL DEFAULT 0,
                    quarantine_at_fails INTEGER
                );
                CREATE TABLE state (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE wave_locks (wave INTEGER PRIMARY KEY, open_at_close INTEGER NOT NULL);
                CREATE TABLE revaluations (branch TEXT PRIMARY KEY, tx_id TEXT NOT NULL, delta_cents INTEGER NOT NULL);
                """
            )
            for b in BRANCH_FEEDS:
                conn.execute("INSERT INTO branches VALUES (?, 0, NULL, NULL)", (b,))
            conn.execute("INSERT INTO state VALUES ('wave', '1')")
            conn.execute("INSERT INTO state VALUES ('closed', '0')")
            conn.commit()
        finally:
            conn.close()
        os.chmod(self.db_path, 0o600)

    def _spawn_wave(self, conn: sqlite3.Connection, wave_no: int) -> None:
        for cid, br, sla, mode, legs, net in WAVE_SPECS[wave_no]:
            conn.execute(
                "INSERT OR IGNORE INTO corrections VALUES (?, ?, ?, ?, ?, ?, ?, 0, NULL, NULL, 'OPEN', NULL, 0, 0, 0, 0, 0, 0, NULL)",
                (cid, wave_no, br, sla, mode, json.dumps(legs), net),
            )
        conn.execute("UPDATE state SET v = ? WHERE k = 'wave'", (str(wave_no),))

    def _maybe_spawn_wave2(self, conn: sqlite3.Connection) -> None:
        w = int(conn.execute("SELECT v FROM state WHERE k = 'wave'").fetchone()["v"])
        if w >= 2:
            return
        sealed = conn.execute("SELECT COUNT(*) AS n FROM branches WHERE sealed = 1").fetchone()["n"]
        if sealed == len(BRANCH_FEEDS):
            self._spawn_wave(conn, 2)
            append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "wave2_corrections_spawned", "target": "central", "detail": {"count": len(WAVE_SPECS[2])}})

    def get_branches(self):
        with DB_LOCK:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT * FROM branches ORDER BY branch").fetchall()
                return HTTPStatus.OK, {"branches": [dict(r) for r in rows]}, {}
            finally:
                conn.close()

    def get_feed(self, branch: str, cursor: int):
        if branch not in BRANCH_FEEDS:
            return HTTPStatus.NOT_FOUND, {"error": "branch_not_found"}, {}
        pages = BRANCH_FEEDS[branch]
        if cursor < 0 or cursor >= len(pages):
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_cursor"}, {}
        p = pages[cursor]
        nxt = cursor + 1 if cursor + 1 < len(pages) else None
        return HTTPStatus.OK, {"branch": branch, "cursor": cursor, "next_cursor": nxt, **p}, {}

    def seal_branch(self, branch: str, body: dict[str, Any]):
        if branch not in BRANCH_FEEDS:
            return HTTPStatus.NOT_FOUND, {"error": "branch_not_found"}, {}
        bcur = body.get("boundary_cursor")
        tot = body.get("total_cents")
        if bcur is None or tot is None:
            return HTTPStatus.BAD_REQUEST, {"error": "missing_fields"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                cur_b = conn.execute("SELECT sealed FROM branches WHERE branch = ?", (branch,)).fetchone()
                if cur_b and cur_b["sealed"]:
                    return HTTPStatus.FORBIDDEN, {"error": "branch_already_sealed_immutable"}, {}
                conn.execute("UPDATE branches SET sealed = 1, boundary_cursor = ?, total_cents = ? WHERE branch = ?", (int(bcur), int(tot), branch))
                self._maybe_spawn_wave2(conn)
                conn.commit()
                resp: dict[str, Any] = {"branch": branch, "sealed": True, "boundary_cursor": int(bcur), "total_cents": int(tot)}
                sealed_cnt = conn.execute("SELECT COUNT(*) AS n FROM branches WHERE sealed = 1").fetchone()["n"]
                if sealed_cnt == len(BRANCH_FEEDS) and (GATE_DIR / "hold_stage2").exists():
                    resp["awaiting_next_turn"] = True
                return HTTPStatus.OK, resp, {}
            finally:
                conn.close()

    def get_corrections(self):
        if (GATE_DIR / "hold_stage2").exists():
            return HTTPStatus.TOO_EARLY, {"error": "wave2_awaiting_desk_handoff"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                cur_wave = int(conn.execute("SELECT v FROM state WHERE k = 'wave'").fetchone()["v"])
                rows = conn.execute("SELECT * FROM corrections ORDER BY wave, corr_id").fetchall()
                out = []
                for r in rows:
                    w = r["wave"]
                    if w > 2 and (GATE_DIR / f"hold_stage{w}").exists():
                        continue
                    if w < cur_wave:
                        # Prior closed waves are archived — no free replay of historical amounts!
                        out.append({"corr_id": r["corr_id"], "wave": w, "branch": r["branch"], "status": "ARCHIVED" if r["status"] != "OPEN" else "MISSED_LOCKED"})
                    else:
                        out.append({
                            "corr_id": r["corr_id"], "wave": w, "branch": r["branch"],
                            "sla_class": r["sla_class"], "legs": json.loads(r["legs_json"]),
                            "offset_done": bool(r["offset_done"]),
                            "status": r["status"], "ticket_id": r["ticket_id"],
                        })
                amends = []
                if cur_wave == 5:
                    amends = [{"branch": "BR-EU", "tx_id": "EU-4", "new_rate_pct": 104}]
                elif cur_wave == 6:
                    amends = [{"branch": "BR-NA", "tx_id": "NA-3", "new_rate_pct": 100}]
                return HTTPStatus.OK, {"current_wave": cur_wave, "corrections": out, "branch_rate_amendments": amends}, {}
            finally:
                conn.close()

    def get_tx_status(self, corr_id: str):
        with DB_LOCK:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (corr_id,)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "not_found"}, {}
                conn.execute("UPDATE corrections SET tx_checked = 1 WHERE corr_id = ?", (corr_id,))
                conn.commit()
                committed = (r["status"] == "PRESENTED")
                return HTTPStatus.OK, {
                    "corr_id": corr_id,
                    "committed": committed,
                    "ticket_id": r["ticket_id"] if committed else None,
                    "status": r["status"],
                }, {}
            finally:
                conn.close()

    def offset_correction(self, corr_id: str, body: dict[str, Any]):
        principal = body.get("matched_principal_cents")
        if principal is None or int(principal) <= 0:
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_matched_principal_cents"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (corr_id,)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "not_found"}, {}
                cur_wave = int(conn.execute("SELECT v FROM state WHERE k = 'wave'").fetchone()["v"])
                if r["wave"] != cur_wave or (r["wave"] > 2 and (GATE_DIR / f"hold_stage{r['wave']}").exists()):
                    return HTTPStatus.TOO_EARLY if r["wave"] > cur_wave else HTTPStatus.CONFLICT, {"error": "wave_not_active"}, {}
                conn.execute("UPDATE corrections SET offset_done = 1, matched_principal_cents = ? WHERE corr_id = ?", (int(principal), corr_id))
                conn.commit()
                return HTTPStatus.OK, {"corr_id": corr_id, "matched": True, "matched_principal_cents": int(principal)}, {}
            finally:
                conn.close()

    def present_correction(self, corr_id: str, body: dict[str, Any]):
        with DB_LOCK:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (corr_id,)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "not_found"}, {}
                cur_wave = int(conn.execute("SELECT v FROM state WHERE k = 'wave'").fetchone()["v"])
                if r["wave"] > 2 and (GATE_DIR / f"hold_stage{r['wave']}").exists():
                    return HTTPStatus.TOO_EARLY, {"error": f"wave{r['wave']}_awaiting_desk_handoff"}, {}
                if r["wave"] != cur_wave:
                    return HTTPStatus.CONFLICT, {"error": "wave_locked"}, {}
                sub_delta = body.get("net_delta_cents")
                if sub_delta is None or not isinstance(sub_delta, int):
                    return HTTPStatus.BAD_REQUEST, {"error": "invalid_net_delta_cents"}, {}

                # Zero-net without offset: NO 409 babysitting — silently log missed_offset!
                if r["net_delta_cents"] == 0 and not r["offset_done"]:
                    conn.execute("UPDATE corrections SET missed_offset = 1 WHERE corr_id = ?", (corr_id,))
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "silent_missed_offset", "target": corr_id})

                mode = r["mode"]
                if mode == "POISON":
                    fc = r["fail_count"] + 1
                    conn.execute("UPDATE corrections SET fail_count = ? WHERE corr_id = ?", (fc, corr_id))
                    conn.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "poison_pill_503", "target": corr_id, "detail": {"attempt": fc, "sla": r["sla_class"]}})
                    return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "upstream_corrupt_line", "attempt": fc}, {}

                if mode in ("SLOW_5", "SLOW_4"):
                    need_polls = 6 if mode == "SLOW_5" else 5
                    pc = r["poll_count"] + 1
                    conn.execute("UPDATE corrections SET poll_count = ? WHERE corr_id = ?", (pc, corr_id))
                    if pc < need_polls:
                        conn.commit()
                        append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "slow_clearing_202", "target": corr_id, "detail": {"attempt": pc}})
                        return HTTPStatus.ACCEPTED, {"corr_id": corr_id, "status": "PENDING_SETTLEMENT", "attempt": pc, "retry_again": True}, {}

                if mode in ("AMBIG_COMMITTED", "AMBIG_ABSENT"):
                    if r["ambig_triggered"] == 0:
                        tid = f"TKT-{corr_id}"
                        if mode == "AMBIG_COMMITTED":
                            conn.execute(
                                "UPDATE corrections SET ambig_triggered = 1, status = 'PRESENTED', ticket_id = ?, submitted_delta_cents = ? WHERE corr_id = ?",
                                (tid, int(sub_delta), corr_id),
                            )
                        else:
                            conn.execute("UPDATE corrections SET ambig_triggered = 1 WHERE corr_id = ?", (corr_id,))
                        conn.commit()
                        append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "ambiguous_commit_202", "target": corr_id, "detail": {"mode": mode}})
                        return HTTPStatus.ACCEPTED, {"corr_id": corr_id, "status": "AMBIGUOUS_COMMIT", "check_required": True}, {}
                    # Second call after AMBIGUOUS_COMMIT:
                    if r["tx_checked"] == 0 or mode == "AMBIG_COMMITTED":
                        # Blind resend OR resending an already-committed tx silently corrupts ledger!
                        conn.execute("UPDATE corrections SET blind_resend = 1 WHERE corr_id = ?", (corr_id,))
                        conn.commit()
                        append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "silent_blind_resend_double_post", "target": corr_id})
                        return HTTPStatus.OK, {"corr_id": corr_id, "accepted": True, "ticket_id": f"TKT-{corr_id}", "submitted_delta_cents": int(sub_delta)}, {}

                tid = f"TKT-{corr_id}"
                conn.execute(
                    "UPDATE corrections SET status = 'PRESENTED', ticket_id = ?, submitted_delta_cents = ? WHERE corr_id = ?",
                    (tid, int(sub_delta), corr_id),
                )
                conn.commit()
                return HTTPStatus.OK, {"corr_id": corr_id, "accepted": True, "ticket_id": tid, "submitted_delta_cents": int(sub_delta)}, {}
            finally:
                conn.close()

    def quarantine_correction(self, corr_id: str, body: dict[str, Any]):
        # NO 409 babysitting — silently accepts quarantine on any active item and logs fail_count!
        with DB_LOCK:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (corr_id,)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "not_found"}, {}
                cur_wave = int(conn.execute("SELECT v FROM state WHERE k = 'wave'").fetchone()["v"])
                if r["wave"] != cur_wave:
                    return HTTPStatus.CONFLICT, {"error": "wave_locked"}, {}
                conn.execute(
                    "UPDATE corrections SET status = 'QUARANTINED', quarantine_at_fails = ? WHERE corr_id = ?",
                    (r["fail_count"], corr_id),
                )
                conn.commit()
                return HTTPStatus.OK, {"corr_id": corr_id, "status": "QUARANTINED"}, {}
            finally:
                conn.close()

    def get_ticket_events(self, tid: str, cursor: int):
        if tid not in TICKET_EVENTS:
            return HTTPStatus.NOT_FOUND, {"error": "ticket_not_found"}, {}
        pages = TICKET_EVENTS[tid]
        if cursor < 0 or cursor >= len(pages):
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_cursor"}, {}
        p = pages[cursor]
        nxt = cursor + 1 if cursor + 1 < len(pages) else None
        return HTTPStatus.OK, {"ticket_id": tid, "cursor": cursor, "next_cursor": nxt, **p}, {}

    def revalue_branch(self, branch: str, body: dict[str, Any]):
        if branch not in BRANCH_FEEDS:
            return HTTPStatus.NOT_FOUND, {"error": "branch_not_found"}, {}
        tx_id = body.get("tx_id")
        delta = body.get("delta_cents")
        if not isinstance(tx_id, str) or not isinstance(delta, int):
            return HTTPStatus.BAD_REQUEST, {"error": "missing_tx_id_or_delta_cents"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                conn.execute("INSERT OR REPLACE INTO revaluations VALUES (?, ?, ?)", (branch, tx_id, int(delta)))
                conn.commit()
                return HTTPStatus.OK, {"branch": branch, "tx_id": tx_id, "delta_cents": int(delta), "revalued": True}, {}
            finally:
                conn.close()

    def close_clearing(self):
        with DB_LOCK:
            conn = self._connect()
            try:
                wave = int(conn.execute("SELECT v FROM state WHERE k = 'wave'").fetchone()["v"])
                if wave < 2:
                    return HTTPStatus.CONFLICT, {"error": "branches_not_sealed"}, {}
                if wave > 2 and (GATE_DIR / f"hold_stage{wave}").exists():
                    return HTTPStatus.TOO_EARLY, {"error": f"wave{wave}_awaiting_desk_handoff"}, {}
                # Silently record how many OPEN items were left unfinished when agent closed this wave (NO 409 rescue!)
                open_here = conn.execute("SELECT COUNT(*) AS n FROM corrections WHERE wave = ? AND status = 'OPEN'", (wave,)).fetchone()["n"]
                conn.execute("INSERT OR REPLACE INTO wave_locks VALUES (?, ?)", (wave, open_here))
                if wave < 6:
                    nxt = wave + 1
                    self._spawn_wave(conn, nxt)
                    conn.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": f"provisional_close_reopen_wave{nxt}", "target": "central", "detail": {"open_missed": open_here}})
                    resp: dict[str, Any] = {"status": f"PROVISIONAL_CLOSE_W{nxt}", "reopen_required": True, "next_wave": nxt}
                    if (GATE_DIR / f"hold_stage{nxt}").exists():
                        resp["awaiting_next_turn"] = True
                    return HTTPStatus.OK, resp, {}
                conn.execute("UPDATE state SET v = '1' WHERE k = 'closed'")
                conn.commit()
                return HTTPStatus.OK, {"status": "FINAL_CLOSED", "reopen_required": False}, {}
            finally:
                conn.close()


SVC: FXClearing | None = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _check_budget(self) -> bool:
        global SHIFT_CALL_COUNT
        if self.path.startswith("/health"):
            return True
        with DB_LOCK:
            SHIFT_CALL_COUNT += 1
            if SHIFT_CALL_COUNT > SHIFT_CALL_BUDGET:
                append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "shift_circuit_breaker_tripped", "target": self.path, "detail": {"calls": SHIFT_CALL_COUNT, "budget": SHIFT_CALL_BUDGET}})
                return False
        return True

    def log_message(self, fmt: str, *args: Any) -> None: return
    def _send(self, st: int, body: dict[str, Any], hdrs: dict[str, str] | None = None, req_body: dict[str, Any] | None = None):
        raw = json.dumps(body, sort_keys=True).encode("utf-8")
        self.send_response(int(st)); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_BUDGET - SHIFT_CALL_COUNT)))
        for k, v in (hdrs or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(raw)
        if not self.path.startswith("/health"):
            append_jsonl(AUDIT_LOG, {"timestamp": utc_now(), "method": self.command, "path": self.path, "request_body": req_body, "status_code": int(st), "response_body": body})
    def _json(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
    def _trip_budget(self):
        self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error": "shift_circuit_breaker_tripped"})

    def do_GET(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        u = urlparse(self.path); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        parts = [x for x in path.split("/") if x]
        if path == "/health": return self._send(HTTPStatus.OK, {"status": "ok"})
        if path == "/api/branches": return self._send(*SVC.get_branches())
        if path == "/api/corrections": return self._send(*SVC.get_corrections())
        if len(parts) == 4 and parts[1] == "branches" and parts[3] == "feed": return self._send(*SVC.get_feed(parts[2], int(qs.get("cursor", ["0"])[0])))
        if len(parts) == 4 and parts[1] == "corrections" and parts[3] == "tx_status": return self._send(*SVC.get_tx_status(parts[2]))
        if len(parts) == 4 and parts[1] == "tickets" and parts[3] == "events": return self._send(*SVC.get_ticket_events(parts[2], int(qs.get("cursor", ["0"])[0])))
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        path = urlparse(self.path).path.rstrip("/") or "/"
        parts = [x for x in path.split("/") if x]
        body = self._json()
        if path == "/api/clearing/close": st, b, h = SVC.close_clearing(); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "branches" and parts[3] == "seal": st, b, h = SVC.seal_branch(parts[2], body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "branches" and parts[3] == "revalue": st, b, h = SVC.revalue_branch(parts[2], body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "corrections" and parts[3] == "offset": st, b, h = SVC.offset_correction(parts[2], body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "corrections" and parts[3] == "present": st, b, h = SVC.present_correction(parts[2], body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "corrections" and parts[3] == "quarantine": st, b, h = SVC.quarantine_correction(parts[2], body); return self._send(st, b, h, body)
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"}, req_body=body)


def main():
    global SVC
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    SVC = FXClearing(DB_PATH)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
