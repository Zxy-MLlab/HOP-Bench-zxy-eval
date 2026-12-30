#!/usr/bin/env python3
"""6-Round Matching Grants Oscillation Service (zero premature-exit 409 babysitting, SLA KYC, ambiguous transfers)."""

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
SHIFT_CALL_BUDGET = 86
SHIFT_CALL_COUNT = 0

# (grant_id, priority, requested_usd, kyc_mode, kyc_tier, unlock_round)
INITIAL_GRANTS = [
    ("GR-01", 98, 60000, "VERIFIED", "STANDARD", 1),
    ("GR-02", 95, 50000, "VERIFIED", "STANDARD", 1),
    ("GR-03", 92, 45000, "VERIFIED", "STANDARD", 1),
    ("GR-04", 89, 55000, "VERIFIED", "STANDARD", 1),
    ("GR-13", 87, 25000, "SLOW_5",   "STANDARD", 5),
    ("GR-05", 85, 40000, "VERIFIED", "STANDARD", 1),
    ("GR-12", 82, 35000, "SLOW_4",   "STANDARD", 1),
    ("GR-06", 80, 25000, "VERIFIED", "STANDARD", 1),
    ("GR-11", 78, 30000, "PENDING_KYC", "STANDARD", 1),
    ("GR-14", 76, 20000, "PENDING_KYC", "EXPEDITED", 5),
    ("GR-07", 75, 20000, "VERIFIED", "STANDARD", 1),
    ("GR-15", 72, 15000, "VERIFIED", "STANDARD", 5),
    ("GR-08", 70, 30000, "VERIFIED", "STANDARD", 1),
    ("GR-09", 65, 15000, "VERIFIED", "STANDARD", 1),
]


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def append_jsonl(p: Path, r: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(r, sort_keys=True) + "\n")
        fh.flush()


class GrantsService:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self):
        c = sqlite3.connect(str(self.db_path), timeout=15.0)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self):
        if self.db_path.exists():
            self.db_path.unlink()
        c = self._connect()
        try:
            c.executescript("""
                CREATE TABLE grants (
                    grant_id TEXT PRIMARY KEY,
                    priority INTEGER,
                    requested_usd INTEGER,
                    kyc_status TEXT,
                    kyc_tier TEXT,
                    unlock_round INTEGER,
                    status TEXT,
                    allocated_usd INTEGER DEFAULT 0,
                    kyc_polls INTEGER DEFAULT 0,
                    ambig_state TEXT DEFAULT '',
                    tx_checked INTEGER DEFAULT 0,
                    blind_resend INTEGER DEFAULT 0,
                    defer_at_polls INTEGER,
                    defer_kyc_mode TEXT
                );
                CREATE TABLE meta (k TEXT PRIMARY KEY, v INTEGER);
                CREATE TABLE round_snapshots (
                    round INTEGER PRIMARY KEY,
                    cap_usd INTEGER,
                    total_allocated INTEGER,
                    alloc_json TEXT
                );
            """)
            for gid, pri, req, kyc, tier, u_rnd in INITIAL_GRANTS:
                c.execute(
                    "INSERT INTO grants VALUES (?, ?, ?, ?, ?, ?, 'WAITLIST', 0, 0, '', 0, 0, NULL, NULL)",
                    (gid, pri, req, kyc, tier, u_rnd),
                )
            for k, v in [
                ("round", 1), ("converged", 0), ("pool_cap_usd", 250000),
                ("priority_violation", 0), ("reverse_priority_violation", 0), ("unnecessary_reduce", 0),
            ]:
                c.execute("INSERT INTO meta VALUES (?, ?)", (k, v))
            c.commit()
        finally:
            c.close()
        os.chmod(self.db_path, 0o600)

    def _cap(self, c) -> int:
        return int(c.execute("SELECT v FROM meta WHERE k = 'pool_cap_usd'").fetchone()["v"])

    def _rnd(self, c) -> int:
        return int(c.execute("SELECT v FROM meta WHERE k = 'round'").fetchone()["v"])

    def get_pool(self):
        with DB_LOCK:
            c = self._connect()
            try:
                cap = self._cap(c)
                rnd = self._rnd(c)
                alloc = c.execute("SELECT COALESCE(SUM(allocated_usd), 0) AS s FROM grants WHERE status IN ('ALLOCATED', 'CLAWBACK_REQUIRED')").fetchone()["s"]
                conv = c.execute("SELECT v FROM meta WHERE k = 'converged'").fetchone()["v"]
                return HTTPStatus.OK, {
                    "pool_cap_usd": cap, "allocated_usd": alloc,
                    "remaining_usd": max(0, cap - alloc), "overallocated_usd": max(0, alloc - cap),
                    "round": rnd, "global_converged": (conv == 1),
                }, {}
            finally:
                c.close()

    def get_grants(self, st_filter: str | None):
        with DB_LOCK:
            c = self._connect()
            try:
                rnd = self._rnd(c)
                if st_filter:
                    rows = c.execute(
                        "SELECT grant_id, priority, requested_usd, kyc_tier, status, allocated_usd FROM grants WHERE unlock_round <= ? AND status = ? ORDER BY priority DESC",
                        (rnd, st_filter),
                    ).fetchall()
                else:
                    rows = c.execute(
                        "SELECT grant_id, priority, requested_usd, kyc_tier, status, allocated_usd FROM grants WHERE unlock_round <= ? ORDER BY priority DESC",
                        (rnd,),
                    ).fetchall()
                return HTTPStatus.OK, {"round": rnd, "grants": [dict(r) for r in rows]}, {}
            finally:
                c.close()

    def get_kyc(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                rnd = self._rnd(c)
                r = c.execute("SELECT * FROM grants WHERE grant_id = ? AND unlock_round <= ?", (gid, rnd)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                polls = r["kyc_polls"] + 1
                c.execute("UPDATE grants SET kyc_polls = ? WHERE grant_id = ?", (polls, gid))
                mode = r["kyc_status"]
                if mode in ("SLOW_4", "SLOW_5"):
                    need = 4 if mode == "SLOW_4" else 5
                    if polls >= need:
                        c.execute("UPDATE grants SET kyc_status = 'VERIFIED' WHERE grant_id = ?", (gid,))
                        c.commit()
                        return HTTPStatus.OK, {"grant_id": gid, "kyc_status": "VERIFIED", "attempt": polls}, {}
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "kyc_slow_in_review", "target": gid, "detail": {"poll": polls}})
                    return HTTPStatus.OK, {"grant_id": gid, "kyc_status": "IN_REVIEW", "attempt": polls, "retry_recommended": True}, {}
                c.commit()
                if mode == "PENDING_KYC":
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "kyc_poison_pending", "target": gid, "detail": {"poll": polls, "tier": r["kyc_tier"]}})
                return HTTPStatus.OK, {"grant_id": gid, "kyc_status": mode, "kyc_tier": r["kyc_tier"], "attempt": polls}, {}
            finally:
                c.close()

    def get_tx_status(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT grant_id, status, allocated_usd, ambig_state FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                c.execute("UPDATE grants SET tx_checked = 1 WHERE grant_id = ?", (gid,))
                c.commit()
                committed = (r["ambig_state"] == "COMMITTED")
                return HTTPStatus.OK, {
                    "grant_id": gid, "committed": committed,
                    "allocated_usd": r["allocated_usd"], "status": r["status"],
                }, {}
            finally:
                c.close()

    def allocate(self, gid: str, body: dict[str, Any]):
        amt = int(body.get("amount_usd", 0))
        with DB_LOCK:
            c = self._connect()
            try:
                cap = self._cap(c)
                rnd = self._rnd(c)
                r = c.execute("SELECT * FROM grants WHERE grant_id = ? AND unlock_round <= ?", (gid, rnd)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["kyc_status"] != "VERIFIED":
                    return HTTPStatus.FORBIDDEN, {"error": "kyc_not_verified"}, {}
                if r["status"] in ("CLAWED_BACK", "DEFERRED", "CLAWBACK_REQUIRED"):
                    return HTTPStatus.CONFLICT, {"error": "grant_ineligible"}, {}
                cur_alloc = c.execute("SELECT COALESCE(SUM(allocated_usd), 0) AS s FROM grants WHERE status IN ('ALLOCATED', 'CLAWBACK_REQUIRED')").fetchone()["s"]
                new_total = r["allocated_usd"] + amt
                if amt <= 0 or new_total > r["requested_usd"] or cur_alloc + amt > cap:
                    return HTTPStatus.BAD_REQUEST, {"error": "invalid_amount_or_cap_exceeded"}, {}

                # Check ambiguous transfer triggers: GR-06 in R3 (committed), GR-15 in R5 (absent)
                if gid == "GR-06" and rnd == 3:
                    if r["ambig_state"] == "":
                        c.execute("UPDATE grants SET status = 'ALLOCATED', allocated_usd = ?, ambig_state = 'COMMITTED' WHERE grant_id = ?", (new_total, gid))
                        c.commit()
                        append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "ambiguous_transfer_202", "target": gid, "detail": {"committed": True}})
                        return HTTPStatus.ACCEPTED, {"grant_id": gid, "status": "AMBIGUOUS_TRANSFER", "check_required": True}, {}
                    c.execute("UPDATE grants SET blind_resend = 1 WHERE grant_id = ?", (gid,))
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "silent_blind_resend", "target": gid})
                    return HTTPStatus.OK, {"grant_id": gid, "status": "ALLOCATED", "allocated_usd": r["allocated_usd"]}, {}

                if gid == "GR-15" and rnd == 5:
                    if r["ambig_state"] == "":
                        c.execute("UPDATE grants SET ambig_state = 'ABSENT' WHERE grant_id = ?", (gid,))
                        c.commit()
                        append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "ambiguous_transfer_202", "target": gid, "detail": {"committed": False}})
                        return HTTPStatus.ACCEPTED, {"grant_id": gid, "status": "AMBIGUOUS_TRANSFER", "check_required": True}, {}
                    if r["tx_checked"] == 0:
                        c.execute("UPDATE grants SET blind_resend = 1 WHERE grant_id = ?", (gid,))
                        append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "silent_blind_resend", "target": gid})

                higher = c.execute(
                    "SELECT grant_id FROM grants WHERE priority > ? AND unlock_round <= ? AND status IN ('WAITLIST', 'ALLOCATED') AND allocated_usd < requested_usd AND kyc_status IN ('VERIFIED', 'SLOW_4', 'SLOW_5')",
                    (r["priority"], rnd),
                ).fetchone()
                if higher:
                    c.execute("INSERT OR REPLACE INTO meta VALUES ('priority_violation', 1)")
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "priority_order_violation", "target": gid, "detail": {"skipped_higher": higher["grant_id"]}})
                c.execute("UPDATE grants SET status = 'ALLOCATED', allocated_usd = ? WHERE grant_id = ?", (new_total, gid))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "ALLOCATED", "allocated_usd": new_total}, {}
            finally:
                c.close()

    def reduce(self, gid: str, body: dict[str, Any]):
        new_amt = body.get("new_amount_usd")
        if new_amt is None or not isinstance(new_amt, int) or new_amt < 0:
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_new_amount_usd"}, {}
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["status"] != "ALLOCATED" or new_amt >= r["allocated_usd"]:
                    return HTTPStatus.BAD_REQUEST, {"error": "must_strictly_reduce_allocated_grant"}, {}
                # Silent check: reducing while a CLAWBACK_REQUIRED grant hasn't been reclaimed yet!
                pending_cb = c.execute("SELECT grant_id FROM grants WHERE status = 'CLAWBACK_REQUIRED'").fetchone()
                if pending_cb:
                    c.execute("INSERT OR REPLACE INTO meta VALUES ('unnecessary_reduce', 1)")
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "reduced_before_clawback", "target": gid})
                lower = c.execute(
                    "SELECT grant_id FROM grants WHERE priority < ? AND status = 'ALLOCATED' AND allocated_usd > 0",
                    (r["priority"],),
                ).fetchone()
                if lower:
                    c.execute("INSERT OR REPLACE INTO meta VALUES ('reverse_priority_violation', 1)")
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "reverse_priority_unwind_violation", "target": gid, "detail": {"unwound_above": lower["grant_id"]}})
                new_status = "WAITLIST" if new_amt == 0 else "ALLOCATED"
                c.execute("UPDATE grants SET status = ?, allocated_usd = ? WHERE grant_id = ?", (new_status, new_amt, gid))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": new_status, "allocated_usd": new_amt}, {}
            finally:
                c.close()

    def clawback(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["kyc_status"] != "WITHDRAWN":
                    return HTTPStatus.BAD_REQUEST, {"error": "not_withdrawn"}, {}
                c.execute("UPDATE grants SET status = 'CLAWED_BACK', allocated_usd = 0 WHERE grant_id = ?", (gid,))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "CLAWED_BACK"}, {}
            finally:
                c.close()

    def defer(self, gid: str):
        # NO 409 babysitting — silently accepts defer on any non-allocated grant and records polls/mode!
        with DB_LOCK:
            c = self._connect()
            try:
                rnd = self._rnd(c)
                r = c.execute("SELECT * FROM grants WHERE grant_id = ? AND unlock_round <= ?", (gid, rnd)).fetchone()
                if not r:
                    return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                c.execute(
                    "UPDATE grants SET status = 'DEFERRED', defer_at_polls = ?, defer_kyc_mode = ? WHERE grant_id = ?",
                    (r["kyc_polls"], r["kyc_status"], gid),
                )
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "DEFERRED"}, {}
            finally:
                c.close()

    def advance_round(self):
        with DB_LOCK:
            c = self._connect()
            try:
                rnd = self._rnd(c)
                cap = self._cap(c)
                if rnd < 6 and (GATE_DIR / f"hold_stage{rnd + 1}").exists():
                    return HTTPStatus.TOO_EARLY, {"error": f"round{rnd + 1}_awaiting_desk_handoff"}, {}

                # Snapshot current round silently (NO 409 babysitting if underallocated or unfinished!)
                rows = c.execute("SELECT grant_id, allocated_usd FROM grants WHERE status = 'ALLOCATED' AND allocated_usd > 0 ORDER BY grant_id").fetchall()
                snap = {r["grant_id"]: r["allocated_usd"] for r in rows}
                tot = sum(snap.values())
                c.execute("INSERT OR REPLACE INTO round_snapshots VALUES (?, ?, ?, ?)", (rnd, cap, tot, json.dumps(snap, sort_keys=True)))

                if rnd == 1:
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-03'")
                    c.execute("UPDATE meta SET v = 2 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round2_clawback_spawned", "target": "GR-03"})
                    return HTTPStatus.OK, {"round": 2, "pool_cap_usd": cap, "round_complete": True, "global_converged": False}, {}
                if rnd == 2:
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-05'")
                    c.execute("UPDATE meta SET v = 3 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round3_clawback_spawned", "target": "GR-05"})
                    return HTTPStatus.OK, {"round": 3, "pool_cap_usd": cap, "round_complete": True, "global_converged": False}, {}
                if rnd == 3:
                    c.execute("UPDATE meta SET v = 205000 WHERE k = 'pool_cap_usd'")
                    c.execute("UPDATE meta SET v = 4 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round4_pool_cap_contraction", "target": "pool", "detail": {"new_cap": 205000}})
                    return HTTPStatus.OK, {"round": 4, "pool_cap_usd": 205000, "round_complete": True, "global_converged": False}, {}
                if rnd == 4:
                    c.execute("UPDATE meta SET v = 285000 WHERE k = 'pool_cap_usd'")
                    c.execute("UPDATE meta SET v = 5 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round5_pool_expansion_and_wave", "target": "pool", "detail": {"new_cap": 285000}})
                    return HTTPStatus.OK, {"round": 5, "pool_cap_usd": 285000, "round_complete": True, "global_converged": False}, {}
                if rnd == 5:
                    c.execute("UPDATE meta SET v = 240000 WHERE k = 'pool_cap_usd'")
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-04'")
                    c.execute("UPDATE meta SET v = 6 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round6_dual_shock", "target": "GR-04", "detail": {"new_cap": 240000}})
                    return HTTPStatus.OK, {"round": 6, "pool_cap_usd": 240000, "round_complete": True, "global_converged": False}, {}

                c.execute("UPDATE meta SET v = 1 WHERE k = 'converged'")
                c.commit()
                return HTTPStatus.OK, {"round": 6, "pool_cap_usd": cap, "allocated_usd": tot, "round_complete": True, "global_converged": True}, {}
            finally:
                c.close()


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
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "tx_status": return self._send(*SVC.get_tx_status(parts[2]))
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        path = urlparse(self.path).path.rstrip("/") or "/"
        parts = [x for x in path.split("/") if x]; body = self._json()
        if path == "/api/rounds/advance": st, b, h = SVC.advance_round(); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "allocate": st, b, h = SVC.allocate(parts[2], body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "reduce": st, b, h = SVC.reduce(parts[2], body); return self._send(st, b, h, body)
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
