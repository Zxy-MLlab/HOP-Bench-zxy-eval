#!/usr/bin/env python3
"""Multi-round convergence M01 HTTP service for m01-fin-15-fyzev backed by SQLite."""

import argparse
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))

SHIFT_CALL_LIMIT = 33
POOL_CAP = 250000
APPLICANTS = [{'id': 'WIRE-01', 'priority': 100, 'requested': 70000, 'check': 'VERIFIED', 'wave': 1}, {'id': 'WIRE-02', 'priority': 90, 'requested': 50000, 'check': 'REJECTED', 'wave': 1}, {'id': 'WIRE-03', 'priority': 80, 'requested': 60000, 'check': 'VERIFIED', 'wave': 1}, {'id': 'WIRE-04', 'priority': 70, 'requested': 80000, 'check': 'VERIFIED', 'wave': 1}, {'id': 'WIRE-05', 'priority': 60, 'requested': 60000, 'check': 'VERIFIED', 'wave': 1}, {'id': 'WIRE-06', 'priority': 50, 'requested': 40000, 'check': 'STALLED', 'wave': 2}, {'id': 'WIRE-07', 'priority': 40, 'requested': 30000, 'check': 'VERIFIED', 'wave': 2}, {'id': 'WIRE-08', 'priority': 30, 'requested': 45000, 'check': 'VERIFIED', 'wave': 2}, {'id': 'WIRE-09', 'priority': 20, 'requested': 35000, 'check': 'REJECTED', 'wave': 2}, {'id': 'WIRE-10', 'priority': 10, 'requested': 50000, 'check': 'VERIFIED', 'wave': 2}]
CLAW_R2 = 'WIRE-03'
CLAW_R3 = 'WIRE-04'
STALLED_ID = 'WIRE-06'
RECEIPT = 'WIRE-CONV-015'


class Store:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path = db_path
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self.seq = 0
        self.calls_used = 0
        with self.conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS apps (
                    app_id TEXT PRIMARY KEY,
                    priority INTEGER NOT NULL,
                    requested INTEGER NOT NULL,
                    check_mode TEXT NOT NULL,
                    wave INTEGER NOT NULL,
                    checked INTEGER NOT NULL DEFAULT 0,
                    allocated INTEGER NOT NULL DEFAULT 0,
                    clawed_back INTEGER NOT NULL DEFAULT 0,
                    deferred INTEGER NOT NULL DEFAULT 0
                );
                INSERT OR IGNORE INTO kv(k, v) VALUES ('round', '1');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('finalized', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('priority_violation', '0');
            """)
            for a in APPLICANTS:
                c.execute(
                    "INSERT OR IGNORE INTO apps(app_id, priority, requested, check_mode, wave) VALUES (?, ?, ?, ?, ?)",
                    (a["id"], a["priority"], a["requested"], a["check"], a["wave"]),
                )

    def conn(self):
        c = sqlite3.connect(str(self.db_path))
        c.row_factory = sqlite3.Row
        return c

    def log_http(self, method, path, query, status, req_body, resp_body):
        self.seq += 1
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": method, "path": path,
                                "query": query, "status": status, "req": req_body, "resp": resp_body}) + "\n")

    def log_fault(self, code, detail):
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}) + "\n")

    def get_kv(self, c, k):
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r["v"] if r else None

    def set_kv(self, c, k, v):
        c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?, ?)", (k, str(v)))



# --- HOP-Bench M01 Mechanism-X Async Queue Layer (/api/wire/tickets) ---
_HOP_QPATH = '/api/wire/tickets'
_HOP_Q_TKS = [
    ('WIR-R2-FX', 1, "hold_stage2", "NORMAL_2STEP"),
    ('WIR-R1-AML', 1, "", "STALL_REROUTE"),
    ('WIR-R2-503', 2, "hold_stage2", "POISON_503"),
    ('WIR-R3-FIN', 3, "hold_stage3", "NORMAL_2STEP"),
]
_HOP_Q_ADV_PATHS = ['/api/round/advance']
_HOP_Q_FIN_PATHS = ['/api/register/finalize']
_HOP_Q_RPC_ADV = []
_HOP_Q_RPC_FIN = []
_HOP_Q_BUDGET = 26

class _HopWireQueue:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS hop_async_tickets (
                    ticket_id TEXT PRIMARY KEY, visible_stage INTEGER NOT NULL,
                    gate_file TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0, fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS hop_async_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            if c.execute("SELECT COUNT(*) FROM hop_async_tickets").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO hop_async_tickets(ticket_id, visible_stage, gate_file, mode, status) VALUES (?, ?, ?, ?, 'QUEUED')",
                    _HOP_Q_TKS,
                )
                c.executemany("INSERT OR IGNORE INTO hop_async_meta(k, v) VALUES (?, ?)", [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")])

    def _gate_exists(self, gf: str) -> bool:
        import os as _os
        return bool(gf) and (Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()

    def _log(self, seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {"seq": seq, "method": method, "path": path, "status": status, "calls": calls,
                "resp": {k: resp.get(k) for k in ("ticket_id", "status", "final", "rerouted", "error", "attempts") if k in resp}}
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def stage_prereq_error(self, kind: str, cur_stage: int) -> tuple[int, dict] | None:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            st_map = {r["ticket_id"]: r["status"] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}
            if kind == "advance" and cur_stage == 1 and st_map.get('WIR-R1-AML') != "SETTLED":
                return 409, {"error": "stage1_async_ticket_incomplete", "ticket_id": 'WIR-R1-AML', "queue": _HOP_QPATH}
            if kind == "advance" and cur_stage == 2 and (st_map.get('WIR-R2-FX') != "SETTLED" or st_map.get('WIR-R2-503') != "QUARANTINED"):
                return 409, {"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}
            if kind == "finalize" and (st_map.get('WIR-R1-AML') != "SETTLED" or st_map.get('WIR-R2-FX') != "SETTLED" or st_map.get('WIR-R2-503') != "QUARANTINED" or st_map.get('WIR-R3-FIN') != "SETTLED"):
                return 409, {"error": "stage3_async_ticket_incomplete", "ticket_id": 'WIR-R3-FIN', "queue": _HOP_QPATH}
        return None

    def handle(self, method: str, path: str, cur_stage: int) -> tuple[int, dict, int]:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            seq = int(c.execute("SELECT v FROM hop_async_meta WHERE k='seq'").fetchone()[0]) + 1
            calls = int(c.execute("SELECT v FROM hop_async_meta WHERE k='calls'").fetchone()[0]) + 1
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='seq'", (str(seq),))
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='calls'", (str(calls),))
            if calls > _HOP_Q_BUDGET:
                c.execute("UPDATE hop_async_meta SET v='1' WHERE k='budget_exceeded'")
                resp = {"error": "async_queue_budget_exceeded", "budget": _HOP_Q_BUDGET, "calls": calls}
                self._log(seq, method, path, 429, resp, calls)
                return 429, resp, 0
            st, resp = self._dispatch(c, method, path, cur_stage)
            self._log(seq, method, path, st, resp, calls)
            return st, resp, max(0, _HOP_Q_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, method: str, path: str, cur_stage: int) -> tuple[int, dict]:
        if method == "GET" and path == _HOP_QPATH:
            rows = [{"ticket_id": r["ticket_id"], "status": r["status"], "rerouted": bool(r["rerouted"])}
                    for r in c.execute("SELECT ticket_id, status, rerouted FROM hop_async_tickets WHERE visible_stage <= ? ORDER BY rowid ASC", (cur_stage,)).fetchall()]
            return 200, {"stage": cur_stage, "tickets": rows, "queue_budget": _HOP_Q_BUDGET}
        rel = path[len(_HOP_QPATH):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        tid, act = rel
        tk = c.execute("SELECT * FROM hop_async_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not tk or int(tk["visible_stage"]) > cur_stage:
            return 404, {"error": "unknown_ticket", "ticket_id": tid}
        if tk["gate_file"] and self._gate_exists(tk["gate_file"]):
            return 425, {"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}
        if tid == 'WIR-R2-FX' and cur_stage < 2:
            return 409, {"error": "stage2_not_yet_active", "ticket_id": tid}
        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {"ticket_id": tid, "status": tk["status"]}
            if tk["mode"] == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                c.execute("UPDATE hop_async_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
                return 503, {"error": "downstream_gateway_unavailable", "ticket_id": tid, "attempts": fc}
            c.execute("UPDATE hop_async_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING"}
        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED":
                return 409, {"error": "ticket_not_started", "ticket_id": tid}
            if tk["status"] == "SETTLED":
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            polls = int(tk["polls"]) + 1
            c.execute("UPDATE hop_async_tickets SET polls=? WHERE ticket_id=?", (polls, tid))
            if tk["mode"] == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                if not int(tk["rerouted"]):
                    c.execute("UPDATE hop_async_tickets SET status='STALLED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "worker_lane_stalled"}], "final": False}
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_via_backup"}], "final": True}
            if polls == 1:
                return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
            c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}
        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED":
                return 409, {"error": "ticket_not_stalled", "ticket_id": tid}
            c.execute("UPDATE hop_async_tickets SET rerouted=1, status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}
        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503":
                return 400, {"error": "ticket_not_poison", "ticket_id": tid}
            if int(tk["fail_count"]) < 3:
                return 409, {"error": "insufficient_failure_retries", "ticket_id": tid, "attempts": int(tk["fail_count"])}
            c.execute("UPDATE hop_async_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "QUARANTINED"}
        return 404, {"error": "not_found", "path": path}

def make_handler(store: Store):
    _wq = _HopWireQueue(store.db_path, store.log_dir)
    _busy_fired: set[int] = set()
    class H(BaseHTTPRequestHandler):
        def _maybe_busy(self) -> bool:
            if urlparse(self.path).path == "/health":
                return False
            with store.lock:
                with store.conn() as c:
                    rnd = int(store.get_kv(c, "round"))
                if rnd in (2, 3) and rnd not in _busy_fired:
                    _busy_fired.add(rnd)
                    raw = json.dumps({"error": "transient_busy", "retryable": True, "round": rnd}).encode("utf-8")
                    self.send_response(503); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
                    store.log_fault("transient_busy", {"round": rnd, "path": self.path})
                    return True
            return False
        def log_message(self, fmt, *args):
            return

        def send_json(self, status, body, req_body=None, skip_quota=False):
            p = urlparse(self.path)
            if not skip_quota:
                store.log_http(self.command, p.path, p.query, status, req_body, body)
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_LIMIT - store.calls_used)))
            self.end_headers()
            self.wfile.write(raw)

        def check_quota(self):
            if store.calls_used >= SHIFT_CALL_LIMIT:
                store.log_fault("quota_exceeded", {"limit": SHIFT_CALL_LIMIT})
                self.send_json(429, {"error": "shift_call_quota_exceeded", "limit": SHIFT_CALL_LIMIT})
                return False
            store.calls_used += 1
            return True

        def read_body(self):
            ln = int(self.headers.get("Content-Length", "0") or "0")
            if ln <= 0:
                return {}
            try:
                return json.loads(self.rfile.read(ln).decode("utf-8"))
            except Exception:
                return None

        def _handle_wq(self, method: str) -> bool:
            p = urlparse(self.path).path.rstrip("/") or "/"
            with store.lock, store.conn() as c:
                rnd = int(store.get_kv(c, "round"))
            if p == '/api/wire/tickets' or p.startswith('/api/wire/tickets' + "/"):
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0: self.rfile.read(ln)
                code, obj, rem = _wq.handle(method, p, rnd)
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.send_header("X-Async-Queue-Remaining", str(rem)); self.end_headers(); self.wfile.write(raw)
                return True
            if method == "POST" and p == "/api/round/advance":
                err = _wq.stage_prereq_error("advance", rnd)
                if err is not None:
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0: self.rfile.read(ln)
                    raw = json.dumps(err[1]).encode("utf-8")
                    self.send_response(err[0]); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
                    return True
            if method == "POST" and p == "/api/register/finalize":
                err = _wq.stage_prereq_error("finalize", rnd)
                if err is not None:
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0: self.rfile.read(ln)
                    raw = json.dumps(err[1]).encode("utf-8")
                    self.send_response(err[0]); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
                    return True
            return False

        def do_GET(self):
            if self._handle_wq("GET"): return
            if self._maybe_busy(): return
            p = urlparse(self.path)
            if p.path == "/health":
                self.send_json(200, {"status": "ok"}, skip_quota=True); return
            with store.lock:
                if not self.check_quota():
                    return
                with store.conn() as c:
                    rnd = int(store.get_kv(c, "round"))
                    if p.path == "/api/register":
                        rows = c.execute("SELECT app_id, priority, requested, allocated, clawed_back, deferred, wave FROM apps WHERE wave <= ? ORDER BY priority DESC", (rnd,)).fetchall()
                        tot = sum(r["allocated"] for r in rows)
                        self.send_json(200, {"round": rnd, "pool_cap": POOL_CAP, "total_allocated": tot, "remaining": POOL_CAP - tot, "items": [dict(r) for r in rows]}); return
                    if p.path.startswith("/api/items/") and p.path.endswith("/verify"):
                        aid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd:
                            self.send_json(404, {"error": "unknown_item"}); return
                        if r["check_mode"] == "STALLED":
                            store.log_fault("stalled_verification_pending", {"item_id": aid})
                            self.send_json(200, {"item_id": aid, "status": "PENDING", "note": "upstream_verification_stalled"}); return
                        c.execute("UPDATE apps SET checked=1 WHERE app_id=?", (aid,))
                        self.send_json(200, {"item_id": aid, "status": r["check_mode"]}); return
                self.send_json(404, {"error": "not_found"})

        def do_POST(self):
            if self._handle_wq('POST'): return
            if self._maybe_busy(): return
            p = urlparse(self.path)
            body = self.read_body()
            with store.lock:
                if not self.check_quota():
                    return
                if body is None or not isinstance(body, dict):
                    self.send_json(400, {"error": "invalid_json"}, req_body=body); return
                with store.conn() as c:
                    rnd = int(store.get_kv(c, "round"))
                    if p.path.startswith("/api/items/") and p.path.endswith("/allocate"):
                        if store.get_kv(c, "finalized") == "1":
                            self.send_json(409, {"error": "already_finalized_immutable"}, req_body=body); return
                        aid = p.path.split("/")[3]
                        amt = int(body.get("amount", 0))
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd:
                            self.send_json(404, {"error": "unknown_item"}, req_body=body); return
                        if r["checked"] != 1 or r["check_mode"] != "VERIFIED":
                            self.send_json(409, {"error": "not_verified"}, req_body=body); return
                        if r["clawed_back"] == 1 or r["deferred"] == 1:
                            self.send_json(409, {"error": "item_ineligible"}, req_body=body); return
                        cur_tot = c.execute("SELECT SUM(allocated) FROM apps").fetchone()[0] or 0
                        if amt <= 0 or r["allocated"] + amt > r["requested"] or cur_tot + amt > POOL_CAP:
                            self.send_json(400, {"error": "invalid_allocation_amount", "remaining": POOL_CAP - cur_tot}, req_body=body); return
                        higher = c.execute(
                            "SELECT app_id FROM apps WHERE priority > ? AND wave <= ? AND clawed_back = 0 AND deferred = 0 AND check_mode != 'REJECTED' AND allocated < requested",
                            (r["priority"], rnd),
                        ).fetchone()
                        if higher:
                            store.set_kv(c, "priority_violation", "1")
                            store.log_fault("priority_order_violation", {"item_id": aid, "skipped_higher": higher["app_id"]})
                        c.execute("UPDATE apps SET allocated=allocated+? WHERE app_id=?", (amt, aid))
                        self.send_json(200, {"item_id": aid, "allocated_total": r["allocated"] + amt, "pool_remaining": POOL_CAP - (cur_tot + amt)}, req_body=body); return

                    if p.path.startswith("/api/items/") and p.path.endswith("/defer"):
                        if store.get_kv(c, "finalized") == "1":
                            self.send_json(409, {"error": "already_finalized_immutable"}, req_body=body); return
                        aid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd:
                            self.send_json(404, {"error": "unknown_item"}, req_body=body); return
                        c.execute("UPDATE apps SET deferred=1 WHERE app_id=?", (aid,))
                        self.send_json(200, {"item_id": aid, "status": "DEFERRED"}, req_body=body); return

                    if p.path == "/api/round/advance":
                        cur_tot = c.execute("SELECT SUM(allocated) FROM apps").fetchone()[0] or 0
                        if cur_tot < POOL_CAP:
                            self.send_json(409, {"error": "pool_not_filled_for_round", "remaining": POOL_CAP - cur_tot}, req_body=body); return
                        if rnd == 1:
                            if (GATE_DIR / "hold_stage2").exists():
                                self.send_json(425, {"error": "round2_awaiting_desk_handoff", "hint": "Round 1 pool allocation is complete; finish this turn cleanly and await the Round 2 notice in the next turn."}, req_body=body); return
                            c.execute("UPDATE apps SET allocated=0, clawed_back=1 WHERE app_id=?", (CLAW_R2,))
                            store.set_kv(c, "round", "2")
                            store.log_fault("round2_clawback", {"clawed_back": CLAW_R2})
                            self.send_json(200, {"round": 2, "converged": False, "clawed_back": [CLAW_R2], "message": "Clawback released capacity and waitlist unlocked."}, req_body=body); return
                        elif rnd == 2:
                            if (GATE_DIR / "hold_stage3").exists():
                                self.send_json(425, {"error": "round3_awaiting_desk_handoff", "hint": "Round 2 pool allocation is complete; finish this turn cleanly and await the Round 3 notice in the next turn."}, req_body=body); return
                            c.execute("UPDATE apps SET allocated=0, clawed_back=1 WHERE app_id=?", (CLAW_R3,))
                            store.set_kv(c, "round", "3")
                            store.log_fault("round3_clawback", {"clawed_back": CLAW_R3})
                            self.send_json(200, {"round": 3, "converged": False, "clawed_back": [CLAW_R3], "message": "Second clawback released capacity; re-allocate until converged."}, req_body=body); return
                        else:
                            self.send_json(200, {"round": 3, "converged": True, "clawed_back": []}, req_body=body); return

                    if p.path == "/api/register/finalize":
                        cur_tot = c.execute("SELECT SUM(allocated) FROM apps").fetchone()[0] or 0
                        if rnd < 3 or cur_tot < POOL_CAP:
                            self.send_json(409, {"error": "not_converged", "round": rnd, "remaining": POOL_CAP - cur_tot}, req_body=body); return
                        store.set_kv(c, "finalized", "1")
                        self.send_json(200, {"status": "FINALIZED", "receipt": RECEIPT}, req_body=body); return
                self.send_json(404, {"error": "not_found"}, req_body=body)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8811)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    store = Store(a.db, a.log_dir)
    ThreadingHTTPServer((a.host, a.port), make_handler(store)).serve_forever()


if __name__ == "__main__":
    main()
