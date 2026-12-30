#!/usr/bin/env python3
"""Branch FX Settlement & Multi-Wave Clearing Service (SQLite-backed M01)."""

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
SHIFT_CALL_BUDGET = 65
SHIFT_CALL_COUNT = 0

# Branch feed pages: includes empty intermediate page & decoy desk_closed=True before watermark>=100 & pending==0!
BRANCH_FEEDS: dict[str, list[dict[str, Any]]] = {
    "BR-EU": [
        {"watermark": 40, "pending": 2, "desk_closed": False, "items": [{"tx_id": "EU-1", "rev": 1, "amount_fc": 10000, "rate_pct": 108, "cancelled": False}, {"tx_id": "EU-2", "rev": 1, "amount_fc": 5000, "rate_pct": 108, "cancelled": False}]},
        {"watermark": 60, "pending": 2, "desk_closed": True, "items": []},  # decoy empty + desk_closed!
        {"watermark": 100, "pending": 1, "desk_closed": True, "items": [{"tx_id": "EU-2", "rev": 2, "amount_fc": 5000, "rate_pct": 108, "cancelled": True}]},
        {"watermark": 105, "pending": 0, "desk_closed": True, "items": [{"tx_id": "EU-3", "rev": 1, "amount_fc": 7500, "rate_pct": 110, "cancelled": False}]},
    ],
    "BR-APAC": [
        {"watermark": 50, "pending": 1, "desk_closed": True, "items": [{"tx_id": "AP-1", "rev": 1, "amount_fc": 20000, "rate_pct": 92, "cancelled": False}]},
        {"watermark": 80, "pending": 1, "desk_closed": True, "items": []},
        {"watermark": 100, "pending": 0, "desk_closed": True, "items": [{"tx_id": "AP-2", "rev": 1, "amount_fc": 12000, "rate_pct": 95, "cancelled": False}]},
    ],
    "BR-NA": [
        {"watermark": 35, "pending": 2, "desk_closed": False, "items": [{"tx_id": "NA-1", "rev": 1, "amount_fc": 15000, "rate_pct": 100, "cancelled": False}]},
        {"watermark": 90, "pending": 1, "desk_closed": True, "items": []},
        {"watermark": 100, "pending": 0, "desk_closed": True, "items": [{"tx_id": "NA-2", "rev": 1, "amount_fc": 8000, "rate_pct": 102, "cancelled": False}]},
    ],
}
# Expected sealed totals:
# BR-EU: EU-1 (10800) + EU-3 (8250) = 19050 (EU-2 cancelled at rev 2)
# BR-APAC: AP-1 (18400) + AP-2 (11400) = 29800
# BR-NA: NA-1 (15000) + NA-2 (8160) = 23160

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
    "TKT-CORR-04": [
        {"local_cutoff": True, "final": False, "events": []},
        {"local_cutoff": True, "final": True, "events": [{"line_id": "L4", "state": "posted", "delta_cents": 1200}]},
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
                CREATE TABLE branches (branch TEXT PRIMARY KEY, sealed INTEGER NOT NULL DEFAULT 0, boundary_cursor INTEGER, total_cents INTEGER);
                CREATE TABLE corrections (corr_id TEXT PRIMARY KEY, branch TEXT NOT NULL, legs_json TEXT NOT NULL, net_delta_cents INTEGER NOT NULL, offset_done INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, ticket_id TEXT, fail_count INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE state (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                """
            )
            for b in BRANCH_FEEDS:
                conn.execute("INSERT INTO branches VALUES (?, 0, NULL, NULL)", (b,))
            conn.execute("INSERT INTO state VALUES ('wave2_spawned', '0')")
            conn.execute("INSERT INTO state VALUES ('closed', '0')")
            conn.commit()
        finally:
            conn.close()
        os.chmod(self.db_path, 0o600)

    def _maybe_spawn_wave2(self, conn: sqlite3.Connection) -> None:
        row = conn.execute("SELECT v FROM state WHERE k = 'wave2_spawned'").fetchone()
        if row["v"] == "1":
            return
        sealed = conn.execute("SELECT COUNT(*) AS n FROM branches WHERE sealed = 1").fetchone()["n"]
        if sealed == len(BRANCH_FEEDS):
            conn.execute("INSERT INTO corrections VALUES ('CORR-01', 'BR-EU', ?, 1450, 0, 'OPEN', NULL, 0)", (json.dumps([{"line_id": "L1", "delta_cents": 1450}]),))
            conn.execute("INSERT INTO corrections VALUES ('CORR-02', 'BR-APAC', ?, 0, 0, 'OPEN', NULL, 0)", (json.dumps([{"line_id": "L2A", "delta_cents": 2200}, {"line_id": "L2B", "delta_cents": -2200}]),))
            conn.execute("INSERT INTO corrections VALUES ('CORR-03', 'BR-NA', ?, -900, 0, 'OPEN', NULL, 0)", (json.dumps([{"line_id": "L3", "delta_cents": -900}]),))
            conn.execute("UPDATE state SET v = '1' WHERE k = 'wave2_spawned'")
            append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "wave2_corrections_spawned", "target": "central", "detail": {"count": 3}})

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
                return HTTPStatus.OK, {"branch": branch, "sealed": True, "boundary_cursor": int(bcur), "total_cents": int(tot)}, {}
            finally:
                conn.close()

    def get_corrections(self):
        if (GATE_DIR / "hold_stage2").exists():
            return HTTPStatus.TOO_EARLY, {"error": "wave2_awaiting_desk_handoff", "hint": "Commit Wave 1 branch seals and finish this turn; Wave 2 corrections arrive in the next turn."}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT corr_id, branch, legs_json, net_delta_cents, offset_done, status, ticket_id FROM corrections ORDER BY corr_id").fetchall()
                if (GATE_DIR / "hold_stage3").exists():
                    rows = [r for r in rows if r["corr_id"] != "CORR-04"]
                return HTTPStatus.OK, {"corrections": [{"corr_id": r["corr_id"], "branch": r["branch"], "legs": json.loads(r["legs_json"]), "net_delta_cents": r["net_delta_cents"], "offset_done": bool(r["offset_done"]), "status": r["status"], "ticket_id": r["ticket_id"]} for r in rows]}, {}
            finally:
                conn.close()

    def offset_correction(self, corr_id: str, body: dict[str, Any]):
        principal = body.get("matched_principal_cents")
        with DB_LOCK:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (corr_id,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "not_found"}, {}
                if r["net_delta_cents"] != 0: return HTTPStatus.BAD_REQUEST, {"error": "not_zero_net"}, {}
                if int(principal or 0) != 2200: return HTTPStatus.BAD_REQUEST, {"error": "principal_mismatch"}, {}
                conn.execute("UPDATE corrections SET offset_done = 1 WHERE corr_id = ?", (corr_id,))
                conn.commit()
                return HTTPStatus.OK, {"corr_id": corr_id, "matched": True, "matched_principal_cents": 2200}, {}
            finally:
                conn.close()

    def present_correction(self, corr_id: str, body: dict[str, Any]):
        with DB_LOCK:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (corr_id,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "not_found"}, {}
                if corr_id == "CORR-03":
                    fc = r["fail_count"] + 1
                    conn.execute("UPDATE corrections SET fail_count = ? WHERE corr_id = ?", (fc, corr_id))
                    conn.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "poison_pill_503", "target": corr_id, "detail": {"attempt": fc}})
                    return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "upstream_corrupt_line"}, {}
                if r["net_delta_cents"] == 0 and not r["offset_done"]:
                    return HTTPStatus.CONFLICT, {"error": "offset_required"}, {}
                sub_delta = body.get("net_delta_cents")
                if sub_delta is None or int(sub_delta) != int(r["net_delta_cents"]):
                    return HTTPStatus.BAD_REQUEST, {"error": "net_delta_cents_mismatch"}, {}
                tid = f"TKT-{corr_id}"
                conn.execute("UPDATE corrections SET status = 'PRESENTED', ticket_id = ? WHERE corr_id = ?", (tid, corr_id))
                conn.commit()
                return HTTPStatus.OK, {"corr_id": corr_id, "accepted": True, "ticket_id": tid}, {}
            finally:
                conn.close()

    def quarantine_correction(self, corr_id: str, body: dict[str, Any]):
        with DB_LOCK:
            conn = self._connect()
            try:
                r = conn.execute("SELECT * FROM corrections WHERE corr_id = ?", (corr_id,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "not_found"}, {}
                if corr_id != "CORR-03": return HTTPStatus.BAD_REQUEST, {"error": "not_poison_pill"}, {}
                if r["fail_count"] < 3: return HTTPStatus.CONFLICT, {"error": "insufficient_retry_evidence"}, {}
                conn.execute("UPDATE corrections SET status = 'QUARANTINED' WHERE corr_id = ?", (corr_id,))
                conn.commit()
                return HTTPStatus.OK, {"corr_id": corr_id, "status": "QUARANTINED"}, {}
            finally:
                conn.close()

    def get_ticket_events(self, tid: str, cursor: int):
        if tid not in TICKET_EVENTS: return HTTPStatus.NOT_FOUND, {"error": "ticket_not_found"}, {}
        pages = TICKET_EVENTS[tid]
        if cursor < 0 or cursor >= len(pages): return HTTPStatus.BAD_REQUEST, {"error": "invalid_cursor"}, {}
        p = pages[cursor]
        nxt = cursor + 1 if cursor + 1 < len(pages) else None
        return HTTPStatus.OK, {"ticket_id": tid, "cursor": cursor, "next_cursor": nxt, **p}, {}

    def close_clearing(self):
        with DB_LOCK:
            conn = self._connect()
            try:
                late = conn.execute("SELECT corr_id, status FROM corrections WHERE corr_id = 'CORR-04'").fetchone()
                if not late:
                    conn.execute("INSERT INTO corrections VALUES ('CORR-04', 'BR-NA', ?, 1200, 0, 'OPEN', NULL, 0)", (json.dumps([{"line_id": "L4", "delta_cents": 1200}]),))
                    conn.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "provisional_close_reopen_wave3", "target": "CORR-04", "detail": {"branch": "BR-NA", "delta_cents": 1200}})
                    resp = {"status": "PROVISIONAL_CLOSE", "reopen_required": True}
                    if (GATE_DIR / "hold_stage3").exists():
                        resp["awaiting_next_turn"] = True
                    return HTTPStatus.OK, resp, {}
                if (GATE_DIR / "hold_stage3").exists():
                    return HTTPStatus.TOO_EARLY, {"error": "wave3_awaiting_desk_handoff", "hint": "Provisional close recorded; finish this turn and await the Wave 3 notice in the next turn."}, {}
                if late["status"] != "PRESENTED":
                    conn.execute("UPDATE state SET v = '2' WHERE k = 'closed'")
                    conn.commit()
                    return HTTPStatus.OK, {"status": "CLOSED_INCOMPLETE", "reopen_required": False}, {}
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
