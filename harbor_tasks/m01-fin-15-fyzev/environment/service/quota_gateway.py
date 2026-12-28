#!/usr/bin/env python3
"""Multi-round convergence M01 HTTP service for m01-fin-15-fyzev backed by SQLite."""

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

SHIFT_CALL_LIMIT = 60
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


def make_handler(store: Store):
    class H(BaseHTTPRequestHandler):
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

        def do_GET(self):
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
                            c.execute("UPDATE apps SET allocated=0, clawed_back=1 WHERE app_id=?", (CLAW_R2,))
                            store.set_kv(c, "round", "2")
                            store.log_fault("round2_clawback", {"clawed_back": CLAW_R2})
                            self.send_json(200, {"round": 2, "converged": False, "clawed_back": [CLAW_R2], "message": "Clawback released capacity and waitlist unlocked."}, req_body=body); return
                        elif rnd == 2:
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
