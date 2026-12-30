#!/usr/bin/env python3
"""Matching Grants Multi-Round Convergence Service (SQLite-backed M01, 4-round tight-budget)."""

from __future__ import annotations

import json, os, sqlite3, threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("GRANTS_HOST", "127.0.0.1")
PORT = int(os.environ.get("GRANTS_PORT", "8791"))
DB_PATH = Path(os.environ.get("GRANTS_DB_PATH", "/var/lib/grants/register.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
AUDIT_LOG = LOG_DIR / "http_audit.jsonl"
FAULT_LOG = LOG_DIR / "fault_events.jsonl"
DB_LOCK = threading.Lock()
SHIFT_CALL_BUDGET = 52
SHIFT_CALL_COUNT = 0
POOL_CAP = 250000

# (grant_id, priority, requested_usd, kyc_mode)
INITIAL_GRANTS = [
    ("GR-01", 98, 60000, "VERIFIED"),
    ("GR-02", 95, 50000, "TRANSIENT"),    # Clears to VERIFIED on poll #3!
    ("GR-03", 92, 45000, "VERIFIED"),     # Clawed back in Round 2 (45k)
    ("GR-04", 89, 55000, "VERIFIED"),     # Clawed back in Round 4 (55k)
    ("GR-05", 85, 40000, "VERIFIED"),     # Clawed back in Round 3 (40k)
    ("GR-06", 80, 25000, "VERIFIED"),     # R2: 25k
    ("GR-11", 78, 30000, "PENDING_KYC"),  # Permanent poison pill -> defer after 3 polls
    ("GR-07", 75, 20000, "TRANSIENT"),    # R2: clears on poll #3 -> 20k
    ("GR-08", 70, 30000, "VERIFIED"),     # R3: 30k
    ("GR-09", 65, 15000, "VERIFIED"),     # R3: 10k partial -> R4: top up +5k to 15k FIRST!
    ("GR-10", 60, 25000, "VERIFIED"),     # R4: 25k
    ("GR-12", 55, 30000, "VERIFIED"),     # R4: 25k partial
]


def utc_now() -> str: return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
def append_jsonl(p: Path, r: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh: fh.write(json.dumps(r, sort_keys=True) + "\n"); fh.flush()


class GrantsService:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path; self.db_path.parent.mkdir(parents=True, exist_ok=True); self._init_db()
    def _connect(self):
        c = sqlite3.connect(str(self.db_path), timeout=15.0); c.row_factory = sqlite3.Row; return c
    def _init_db(self):
        if self.db_path.exists(): self.db_path.unlink()
        c = self._connect()
        try:
            c.executescript("""
                CREATE TABLE grants (grant_id TEXT PRIMARY KEY, priority INTEGER, requested_usd INTEGER, kyc_mode TEXT, kyc_status TEXT, status TEXT, allocated_usd INTEGER DEFAULT 0, kyc_polls INTEGER DEFAULT 0);
                CREATE TABLE meta (k TEXT PRIMARY KEY, v INTEGER);
            """)
            for gid, pri, req, mode in INITIAL_GRANTS:
                init_kyc = "VERIFIED" if mode == "VERIFIED" else "PENDING_KYC"
                c.execute("INSERT INTO grants VALUES (?, ?, ?, ?, ?, 'WAITLIST', 0, 0)", (gid, pri, req, mode, init_kyc))
            c.execute("INSERT INTO meta VALUES ('round', 1)")
            c.execute("INSERT INTO meta VALUES ('converged', 0)")
            c.commit()
        finally:
            c.close()
        os.chmod(self.db_path, 0o600)

    def get_pool(self):
        with DB_LOCK:
            c = self._connect()
            try:
                alloc = c.execute("SELECT COALESCE(SUM(allocated_usd), 0) AS s FROM grants WHERE status IN ('ALLOCATED', 'CLAWBACK_REQUIRED')").fetchone()["s"]
                rnd = c.execute("SELECT v FROM meta WHERE k = 'round'").fetchone()["v"]
                conv = c.execute("SELECT v FROM meta WHERE k = 'converged'").fetchone()["v"]
                return HTTPStatus.OK, {"pool_cap_usd": POOL_CAP, "allocated_usd": alloc, "remaining_usd": POOL_CAP - alloc, "round": rnd, "global_converged": (conv == 1)}, {}
            finally: c.close()

    def get_grants(self, st_filter: str | None):
        with DB_LOCK:
            c = self._connect()
            try:
                q = "SELECT grant_id, priority, requested_usd, status, allocated_usd FROM grants"
                rows = c.execute(q + (" WHERE status = ?" if st_filter else "") + " ORDER BY priority DESC", (st_filter,) if st_filter else ()).fetchall()
                return HTTPStatus.OK, {"grants": [dict(r) for r in rows]}, {}
            finally: c.close()

    def get_kyc(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT grant_id, kyc_mode, kyc_status, kyc_polls FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                polls = r["kyc_polls"] + 1
                new_kyc = r["kyc_status"]
                if r["kyc_mode"] == "TRANSIENT" and polls >= 3 and new_kyc == "PENDING_KYC":
                    new_kyc = "VERIFIED"
                c.execute("UPDATE grants SET kyc_polls = ?, kyc_status = ? WHERE grant_id = ?", (polls, new_kyc, gid))
                c.commit()
                if new_kyc == "PENDING_KYC":
                    ft = "kyc_transient_pending" if r["kyc_mode"] == "TRANSIENT" else "kyc_poison_pending"
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": ft, "target": gid, "detail": {"poll": polls}})
                return HTTPStatus.OK, {"grant_id": gid, "kyc_status": new_kyc, "polls": polls}, {}
            finally: c.close()

    def allocate(self, gid: str, body: dict[str, Any]):
        amt = int(body.get("amount_usd", 0))
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["kyc_status"] != "VERIFIED": return HTTPStatus.FORBIDDEN, {"error": "kyc_not_verified"}, {}
                if r["status"] not in ("WAITLIST", "ALLOCATED"):
                    return HTTPStatus.BAD_REQUEST, {"error": "invalid_grant_state"}, {}
                cur_alloc = c.execute("SELECT COALESCE(SUM(allocated_usd), 0) AS s FROM grants WHERE status IN ('ALLOCATED', 'CLAWBACK_REQUIRED')").fetchone()["s"]
                new_grant_alloc = int(r["allocated_usd"]) + amt
                if amt <= 0 or new_grant_alloc > int(r["requested_usd"]) or cur_alloc + amt > POOL_CAP:
                    return HTTPStatus.BAD_REQUEST, {"error": "invalid_amount_or_cap_exceeded"}, {}
                # Priority check: no higher-priority grant may be partially allocated or waitlist-verified!
                higher = c.execute(
                    "SELECT grant_id FROM grants WHERE priority > ? AND ((status = 'WAITLIST' AND kyc_status = 'VERIFIED') OR (status = 'ALLOCATED' AND allocated_usd < requested_usd))",
                    (r["priority"],),
                ).fetchone()
                if higher:
                    c.execute("INSERT OR REPLACE INTO meta VALUES ('priority_violation', 1)")
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "priority_order_violation", "target": gid, "detail": {"skipped_higher": higher["grant_id"]}})
                c.execute("UPDATE grants SET status = 'ALLOCATED', allocated_usd = ? WHERE grant_id = ?", (new_grant_alloc, gid))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "ALLOCATED", "allocated_usd": new_grant_alloc}, {}
            finally: c.close()

    def clawback(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["kyc_status"] != "WITHDRAWN": return HTTPStatus.BAD_REQUEST, {"error": "not_withdrawn"}, {}
                c.execute("UPDATE grants SET status = 'CLAWED_BACK', allocated_usd = 0 WHERE grant_id = ?", (gid,))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "CLAWED_BACK"}, {}
            finally: c.close()

    def defer(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["kyc_mode"] != "PENDING_KYC": return HTTPStatus.BAD_REQUEST, {"error": "not_permanently_stalled"}, {}
                if r["kyc_polls"] < 3: return HTTPStatus.CONFLICT, {"error": "insufficient_kyc_checks"}, {}
                c.execute("UPDATE grants SET status = 'DEFERRED' WHERE grant_id = ?", (gid,))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "DEFERRED"}, {}
            finally: c.close()

    def advance_round(self):
        with DB_LOCK:
            c = self._connect()
            try:
                rnd = c.execute("SELECT v FROM meta WHERE k = 'round'").fetchone()["v"]
                alloc = c.execute("SELECT COALESCE(SUM(allocated_usd), 0) AS s FROM grants WHERE status = 'ALLOCATED'").fetchone()["s"]
                if alloc < POOL_CAP:
                    c.execute("UPDATE meta SET v = 2 WHERE k = 'converged'")
                    c.commit()
                    return HTTPStatus.OK, {"round": rnd, "round_complete": True, "global_converged": False, "status": "LOCKED_UNDERALLOCATED"}, {}
                if rnd == 1:
                    if (GATE_DIR / "hold_stage2").exists():
                        return HTTPStatus.TOO_EARLY, {"error": "round2_awaiting_desk_handoff", "awaiting_next_turn": True}, {}
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-03'")
                    c.execute("UPDATE meta SET v = 2 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round2_clawback_spawned", "target": "GR-03", "detail": {"freed_usd": 45000}})
                    return HTTPStatus.OK, {"round": 2, "round_complete": True, "global_converged": False}, {}
                if rnd == 2:
                    g11 = c.execute("SELECT status FROM grants WHERE grant_id = 'GR-11'").fetchone()["status"]
                    if g11 != "DEFERRED":
                        return HTTPStatus.CONFLICT, {"error": "unresolved_stalled_applicant"}, {}
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-05'")
                    c.execute("UPDATE meta SET v = 3 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round3_clawback_spawned", "target": "GR-05", "detail": {"freed_usd": 40000}})
                    return HTTPStatus.OK, {"round": 3, "round_complete": True, "global_converged": False}, {}
                if rnd == 3:
                    if (GATE_DIR / "hold_stage3").exists():
                        return HTTPStatus.TOO_EARLY, {"error": "round4_awaiting_desk_handoff", "awaiting_next_turn": True}, {}
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-04'")
                    c.execute("UPDATE meta SET v = 4 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round4_clawback_spawned", "target": "GR-04", "detail": {"freed_usd": 55000}})
                    return HTTPStatus.OK, {"round": 4, "round_complete": True, "global_converged": False}, {}
                c.execute("UPDATE meta SET v = 1 WHERE k = 'converged'")
                c.commit()
                return HTTPStatus.OK, {"round": 4, "round_complete": True, "global_converged": True}, {}
            finally: c.close()


SVC: GrantsService | None = None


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

    def log_message(self, fmt, *a): return
    def _send(self, st, body, hdrs=None, req_body=None):
        raw = json.dumps(body, sort_keys=True).encode()
        self.send_response(int(st)); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_BUDGET - SHIFT_CALL_COUNT))); self.end_headers(); self.wfile.write(raw)
        if not self.path.startswith("/health"):
            append_jsonl(AUDIT_LOG, {"timestamp": utc_now(), "method": self.command, "path": self.path, "request_body": req_body, "status_code": int(st), "response_body": body})
    def _json(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode()) if n else {}
    def _trip_budget(self):
        self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error": "shift_circuit_breaker_tripped"})

    def do_GET(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        u = urlparse(self.path); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        parts = [x for x in path.split("/") if x]
        if path == "/health": return self._send(HTTPStatus.OK, {"status": "ok"})
        if path == "/api/pool": return self._send(*SVC.get_pool())
        if path == "/api/grants": return self._send(*SVC.get_grants(qs.get("status", [None])[0]))
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "kyc": return self._send(*SVC.get_kyc(parts[2]))
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})
    def do_POST(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        path = urlparse(self.path).path.rstrip("/") or "/"
        parts = [x for x in path.split("/") if x]; body = self._json()
        if path == "/api/rounds/advance": st, b, h = SVC.advance_round(); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "allocate": st, b, h = SVC.allocate(parts[2], body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "clawback": st, b, h = SVC.clawback(parts[2]); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "defer": st, b, h = SVC.defer(parts[2]); return self._send(st, b, h, body)
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"}, req_body=body)


def main():
    global SVC
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    SVC = GrantsService(DB_PATH)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
