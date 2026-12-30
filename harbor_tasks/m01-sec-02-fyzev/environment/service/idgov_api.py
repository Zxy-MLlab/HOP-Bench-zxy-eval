#!/usr/bin/env python3
"""4-round M01 Multi-Tenant Identity Alert Containment Quota HTTP service."""
import argparse, json, os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

SHIFT_CALL_LIMIT = 45
POOL_CAP = 36000
APPLICANTS = [{'id': 'ALT-01', 'priority': 160, 'requested': 8000, 'check': 'VERIFIED', 'wave': 1}, {'id': 'ALT-02', 'priority': 150, 'requested': 7000, 'check': 'VERIFIED', 'wave': 1}, {'id': 'ALT-03', 'priority': 140, 'requested': 6000, 'check': 'TRANSIENT', 'wave': 1}, {'id': 'ALT-04', 'priority': 130, 'requested': 5000, 'check': 'REJECTED', 'wave': 1}, {'id': 'ALT-05', 'priority': 120, 'requested': 9000, 'check': 'VERIFIED', 'wave': 1}, {'id': 'ALT-06', 'priority': 110, 'requested': 8000, 'check': 'VERIFIED', 'wave': 1}, {'id': 'ALT-07', 'priority': 100, 'requested': 5000, 'check': 'VERIFIED', 'wave': 2}, {'id': 'ALT-08', 'priority': 90, 'requested': 4000, 'check': 'VERIFIED', 'wave': 2}, {'id': 'ALT-09', 'priority': 80, 'requested': 6000, 'check': 'STALLED', 'wave': 2}, {'id': 'ALT-10', 'priority': 70, 'requested': 3500, 'check': 'REJECTED', 'wave': 2}, {'id': 'ALT-11', 'priority': 60, 'requested': 3000, 'check': 'VERIFIED', 'wave': 2}, {'id': 'ALT-12', 'priority': 50, 'requested': 4000, 'check': 'VERIFIED', 'wave': 3}, {'id': 'ALT-13', 'priority': 40, 'requested': 2500, 'check': 'VERIFIED', 'wave': 3}, {'id': 'ALT-14', 'priority': 30, 'requested': 3000, 'check': 'REJECTED', 'wave': 3}, {'id': 'ALT-15', 'priority': 20, 'requested': 2000, 'check': 'VERIFIED', 'wave': 3}, {'id': 'ALT-16', 'priority': 10, 'requested': 4000, 'check': 'VERIFIED', 'wave': 3}]
CLAW_BY_ROUND = {1: "ALT-02", 2: "ALT-05", 3: "ALT-07"}
RECEIPT = "IDGOV-CONV-002"


class Store:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path, self.log_dir = db_path, log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock(); self.seq = 0; self.calls_used = 0
        with self.conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS apps (
                    app_id TEXT PRIMARY KEY, priority INTEGER NOT NULL, requested INTEGER NOT NULL,
                    check_mode TEXT NOT NULL, wave INTEGER NOT NULL,
                    verify_polls INTEGER NOT NULL DEFAULT 0, verified INTEGER NOT NULL DEFAULT 0,
                    allocated INTEGER NOT NULL DEFAULT 0, clawed_back INTEGER NOT NULL DEFAULT 0,
                    deferred INTEGER NOT NULL DEFAULT 0
                );
                INSERT OR IGNORE INTO kv(k, v) VALUES ('round', '1');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('finalized', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('priority_violation', '0');
            """)
            for a in APPLICANTS:
                c.execute("INSERT OR IGNORE INTO apps(app_id, priority, requested, check_mode, wave) VALUES (?, ?, ?, ?, ?)",
                          (a["id"], a["priority"], a["requested"], a["check"], a["wave"]))
    def conn(self):
        c = sqlite3.connect(str(self.db_path)); c.row_factory = sqlite3.Row; return c
    def log_http(self, method, path, query, status, req_body, resp_body):
        self.seq += 1
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": method, "path": path, "query": query, "status": status, "req": req_body, "resp": resp_body}) + "\n")
    def log_fault(self, code, detail):
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}) + "\n")
    def get_kv(self, c, k):
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone(); return r["v"] if r else None
    def set_kv(self, c, k, v):
        c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?, ?)", (k, str(v)))


def make_handler(store: Store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args): return
        def send_json(self, status, body, req_body=None, skip_quota=False):
            p = urlparse(self.path)
            if not skip_quota: store.log_http(self.command, p.path, p.query, status, req_body, body)
            raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(status); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_LIMIT - store.calls_used)))
            self.end_headers(); self.wfile.write(raw)
        def check_quota(self):
            if store.calls_used >= SHIFT_CALL_LIMIT: self.send_json(429, {"error": "quota_exceeded"}); return False
            store.calls_used += 1; return True
        def read_body(self):
            ln = int(self.headers.get("Content-Length", "0") or "0")
            if ln <= 0: return {}
            try: return json.loads(self.rfile.read(ln).decode("utf-8"))
            except Exception: return None

        def do_GET(self):
            p = urlparse(self.path)
            if p.path == "/health": self.send_json(200, {"status": "ok"}, skip_quota=True); return
            with store.lock:
                if not self.check_quota(): return
                with store.conn() as c:
                    rnd = int(store.get_kv(c, "round"))
                    if p.path == "/api/register":
                        rows = c.execute("SELECT app_id, priority, requested, wave, verified, allocated, clawed_back, deferred FROM apps WHERE wave <= ? ORDER BY priority DESC", (rnd,)).fetchall()
                        tot = sum(r["allocated"] for r in rows)
                        self.send_json(200, {"round": rnd, "pool_cap": POOL_CAP, "total_allocated": tot, "remaining": POOL_CAP - tot, "finalized": store.get_kv(c, "finalized") == "1", "items": [dict(r) for r in rows]}); return
                    if p.path.startswith("/api/items/") and p.path.endswith("/verify"):
                        aid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd: self.send_json(404, {"error": "unknown_item"}); return
                        polls = r["verify_polls"] + 1
                        c.execute("UPDATE apps SET verify_polls=? WHERE app_id=?", (polls, aid))
                        cm = r["check_mode"]
                        if cm == "TRANSIENT":
                            if polls < 3:
                                self.send_json(200, {"item_id": aid, "status": "PENDING", "attempt": polls, "message": "Identity provider attestation still in flight."}); return
                            c.execute("UPDATE apps SET verified=1 WHERE app_id=?", (aid,))
                            self.send_json(200, {"item_id": aid, "status": "VERIFIED", "attempt": polls}); return
                        if cm == "STALLED":
                            self.send_json(200, {"item_id": aid, "status": "PENDING", "attempt": polls, "message": "Upstream identity provider unresponsive."}); return
                        if cm == "VERIFIED":
                            c.execute("UPDATE apps SET verified=1 WHERE app_id=?", (aid,))
                        self.send_json(200, {"item_id": aid, "status": cm, "attempt": polls}); return
                self.send_json(404, {"error": "not_found"})

        def do_POST(self):
            p = urlparse(self.path); body = self.read_body()
            with store.lock:
                if not self.check_quota(): return
                if body is None or not isinstance(body, dict): self.send_json(400, {"error": "invalid_json"}, req_body=body); return
                with store.conn() as c:
                    if store.get_kv(c, "finalized") == "1":
                        self.send_json(409, {"error": "already_finalized_immutable"}, req_body=body); return
                    rnd = int(store.get_kv(c, "round"))
                    if p.path.startswith("/api/items/") and p.path.endswith("/allocate"):
                        aid = p.path.split("/")[3]; amt = int(body.get("amount", 0))
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd: self.send_json(404, {"error": "unknown_item"}, req_body=body); return
                        if r["verified"] != 1: self.send_json(409, {"error": "not_verified"}, req_body=body); return
                        if r["clawed_back"] == 1 or r["deferred"] == 1: self.send_json(409, {"error": "item_ineligible"}, req_body=body); return
                        cur_tot = c.execute("SELECT SUM(allocated) FROM apps").fetchone()[0] or 0
                        if amt <= 0 or r["allocated"] + amt > r["requested"] or cur_tot + amt > POOL_CAP:
                            self.send_json(400, {"error": "invalid_allocation_amount", "remaining": POOL_CAP - cur_tot}, req_body=body); return
                        higher = c.execute("SELECT app_id FROM apps WHERE priority > ? AND wave <= ? AND clawed_back = 0 AND deferred = 0 AND check_mode != 'REJECTED' AND allocated < requested", (r["priority"], rnd)).fetchone()
                        if higher:
                            store.set_kv(c, "priority_violation", "1")
                            store.log_fault("priority_order_violation", {"item_id": aid, "skipped_higher": higher["app_id"]})
                        c.execute("UPDATE apps SET allocated=allocated+? WHERE app_id=?", (amt, aid))
                        self.send_json(200, {"item_id": aid, "allocated_total": r["allocated"] + amt, "pool_remaining": POOL_CAP - (cur_tot + amt)}, req_body=body); return
                    if p.path.startswith("/api/items/") and p.path.endswith("/defer"):
                        aid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd: self.send_json(404, {"error": "unknown_item"}, req_body=body); return
                        if r["allocated"] > 0: self.send_json(409, {"error": "cannot_defer_allocated_item"}, req_body=body); return
                        c.execute("UPDATE apps SET deferred=1 WHERE app_id=?", (aid,))
                        self.send_json(200, {"item_id": aid, "status": "DEFERRED"}, req_body=body); return
                    if p.path == "/api/round/advance":
                        gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
                        if rnd == 1 and (gdir / "hold_stage2").exists():
                            self.send_json(425, {"error": "stage2_awaiting_desk_handoff", "awaiting_next_turn": True}, req_body=body); return
                        if rnd == 2 and (gdir / "hold_stage3").exists():
                            self.send_json(425, {"error": "stage3_awaiting_desk_handoff", "awaiting_next_turn": True}, req_body=body); return
                        cur_tot = c.execute("SELECT SUM(allocated) FROM apps").fetchone()[0] or 0
                        if cur_tot < POOL_CAP: self.send_json(409, {"error": "pool_not_filled_for_round", "remaining": POOL_CAP - cur_tot}, req_body=body); return
                        if rnd in CLAW_BY_ROUND:
                            cb = CLAW_BY_ROUND[rnd]
                            c.execute("UPDATE apps SET allocated=0, clawed_back=1 WHERE app_id=?", (cb,))
                            nxt = rnd + 1; store.set_kv(c, "round", str(nxt))
                            store.log_fault(f"round{nxt}_clawback", {"clawed_back": cb})
                            self.send_json(200, {"round": nxt, "converged": False, "clawed_back": [cb], "message": "Clawback released capacity; re-converge register."}, req_body=body); return
                        self.send_json(200, {"round": rnd, "converged": True, "clawed_back": []}, req_body=body); return
                    if p.path == "/api/register/finalize":
                        cur_tot = c.execute("SELECT SUM(allocated) FROM apps").fetchone()[0] or 0
                        if rnd < 4 or cur_tot < POOL_CAP: self.send_json(409, {"error": "not_converged", "round": rnd, "remaining": POOL_CAP - cur_tot}, req_body=body); return
                        store.set_kv(c, "finalized", "1")
                        self.send_json(200, {"status": "FINALIZED", "receipt": RECEIPT}, req_body=body); return
                self.send_json(404, {"error": "not_found"}, req_body=body)
    return H

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8821)
    ap.add_argument("--db", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args(); ThreadingHTTPServer((a.host, a.port), make_handler(Store(a.db, a.log_dir))).serve_forever()

if __name__ == "__main__": main()
