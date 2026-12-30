#!/usr/bin/env python3
"""6-Round Corridor-Capped Liquidity Pool Service (zero premature-exit 409 babysitting, SLA tiers, ambiguous transfers)."""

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

SHIFT_CALL_LIMIT = 96
POOL_CAP = 250000
R1_CORRIDORS = {"EUR-SEPA": 130000, "GBP-CHAPS": 100000, "SGD-FAST": 100000}
R4_CORRIDORS = {"EUR-SEPA": 180000, "GBP-CHAPS": 100000, "SGD-FAST": 40000}
R5_CORRIDORS = {"EUR-SEPA": 180000, "GBP-CHAPS": 20000,  "SGD-FAST": 90000}
R6_CORRIDORS = {"EUR-SEPA": 140000, "GBP-CHAPS": 60000,  "SGD-FAST": 90000}

# check modes: VERIFIED | REJECTED | STALLED | SLOW_4 | SLOW_5
APPLICANTS = [
    {"id": "WIRE-01", "priority": 100, "corridor": "EUR-SEPA",  "requested": 70000, "check": "VERIFIED", "tier": "STANDARD",   "wave": 1},
    {"id": "WIRE-11", "priority": 95,  "corridor": "EUR-SEPA",  "requested": 50000, "check": "VERIFIED", "tier": "STANDARD",   "wave": 4},
    {"id": "WIRE-02", "priority": 90,  "corridor": "GBP-CHAPS", "requested": 50000, "check": "REJECTED", "tier": "STANDARD",   "wave": 1},
    {"id": "WIRE-03", "priority": 80,  "corridor": "GBP-CHAPS", "requested": 60000, "check": "VERIFIED", "tier": "STANDARD",   "wave": 1},
    {"id": "WIRE-04", "priority": 70,  "corridor": "SGD-FAST",  "requested": 80000, "check": "VERIFIED", "tier": "STANDARD",   "wave": 1},
    {"id": "WIRE-12", "priority": 65,  "corridor": "SGD-FAST",  "requested": 25000, "check": "SLOW_5",   "tier": "STANDARD",   "wave": 5},
    {"id": "WIRE-05", "priority": 60,  "corridor": "EUR-SEPA",  "requested": 60000, "check": "VERIFIED", "tier": "STANDARD",   "wave": 1},
    {"id": "WIRE-06", "priority": 50,  "corridor": "GBP-CHAPS", "requested": 40000, "check": "STALLED",  "tier": "STANDARD",   "wave": 2},
    {"id": "WIRE-13", "priority": 45,  "corridor": "GBP-CHAPS", "requested": 20000, "check": "STALLED",  "tier": "FAST_TRACK", "wave": 5},
    {"id": "WIRE-07", "priority": 40,  "corridor": "SGD-FAST",  "requested": 30000, "check": "SLOW_4",   "tier": "STANDARD",   "wave": 2},
    {"id": "WIRE-14", "priority": 35,  "corridor": "EUR-SEPA",  "requested": 20000, "check": "VERIFIED", "tier": "STANDARD",   "wave": 6},
    {"id": "WIRE-08", "priority": 30,  "corridor": "SGD-FAST",  "requested": 45000, "check": "VERIFIED", "tier": "STANDARD",   "wave": 2},
    {"id": "WIRE-09", "priority": 20,  "corridor": "EUR-SEPA",  "requested": 35000, "check": "REJECTED", "tier": "STANDARD",   "wave": 2},
    {"id": "WIRE-10", "priority": 10,  "corridor": "GBP-CHAPS", "requested": 50000, "check": "VERIFIED", "tier": "STANDARD",   "wave": 2},
]
RECEIPT = "WIRE-CONV-015-R6"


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
                CREATE TABLE IF NOT EXISTS corridors (corridor TEXT PRIMARY KEY, cap INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS apps (
                    app_id TEXT PRIMARY KEY,
                    priority INTEGER NOT NULL,
                    corridor TEXT NOT NULL,
                    requested INTEGER NOT NULL,
                    check_mode TEXT NOT NULL,
                    verify_tier TEXT NOT NULL,
                    wave INTEGER NOT NULL,
                    checked INTEGER NOT NULL DEFAULT 0,
                    verify_polls INTEGER NOT NULL DEFAULT 0,
                    allocated INTEGER NOT NULL DEFAULT 0,
                    clawed_back INTEGER NOT NULL DEFAULT 0,
                    clawback_pending INTEGER NOT NULL DEFAULT 0,
                    deferred INTEGER NOT NULL DEFAULT 0,
                    defer_at_polls INTEGER,
                    defer_mode TEXT,
                    ambig_state TEXT DEFAULT '',
                    tx_checked INTEGER NOT NULL DEFAULT 0,
                    blind_resend INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS round_snapshots (
                    round INTEGER PRIMARY KEY,
                    alloc_json TEXT NOT NULL,
                    corridors_json TEXT NOT NULL
                );
                INSERT OR IGNORE INTO kv(k, v) VALUES ('round', '1');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('finalized', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('priority_violation', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('unnecessary_release', '0');
            """)
            for cor, cap in R1_CORRIDORS.items():
                c.execute("INSERT OR IGNORE INTO corridors(corridor, cap) VALUES (?, ?)", (cor, cap))
            for a in APPLICANTS:
                c.execute(
                    "INSERT OR IGNORE INTO apps(app_id, priority, corridor, requested, check_mode, verify_tier, wave) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (a["id"], a["priority"], a["corridor"], a["requested"], a["check"], a["tier"], a["wave"]),
                )

    def conn(self):
        c = sqlite3.connect(str(self.db_path))
        c.row_factory = sqlite3.Row
        return c

    def log_http(self, method, path, query, status, req_body, resp_body):
        self.seq += 1
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({
                "seq": self.seq, "ts": round(time.time(), 4), "method": method, "path": path,
                "query": query, "status": status, "req": req_body, "resp": resp_body,
            }) + "\n")

    def log_fault(self, code, detail):
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}) + "\n")

    def get_kv(self, c, k):
        r = c.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r["v"] if r else None

    def set_kv(self, c, k, v):
        c.execute("INSERT OR REPLACE INTO kv(k, v) VALUES (?, ?)", (k, str(v)))

    def corridor_summary(self, c):
        caps = {r["corridor"]: r["cap"] for r in c.execute("SELECT corridor, cap FROM corridors ORDER BY corridor").fetchall()}
        used = {cor: 0 for cor in caps}
        for r in c.execute("SELECT corridor, SUM(allocated) AS s FROM apps GROUP BY corridor").fetchall():
            used[r["corridor"]] = int(r["s"] or 0)
        return {cor: {"cap": caps[cor], "allocated": used[cor], "remaining": caps[cor] - used[cor]} for cor in sorted(caps)}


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
                        rows = c.execute(
                            "SELECT app_id, priority, corridor, requested, verify_tier, allocated, clawed_back, clawback_pending, deferred, wave FROM apps WHERE wave <= ? ORDER BY priority DESC",
                            (rnd,),
                        ).fetchall()
                        tot = sum(r["allocated"] for r in rows)
                        self.send_json(200, {
                            "round": rnd, "pool_cap": POOL_CAP, "total_allocated": tot,
                            "remaining": POOL_CAP - tot, "corridors": store.corridor_summary(c),
                            "items": [dict(r) for r in rows],
                        }); return
                    if p.path.startswith("/api/items/") and p.path.endswith("/verify"):
                        aid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd:
                            self.send_json(404, {"error": "unknown_item"}); return
                        polls = r["verify_polls"] + 1
                        c.execute("UPDATE apps SET verify_polls=? WHERE app_id=?", (polls, aid))
                        if r["check_mode"] == "STALLED":
                            store.log_fault("stalled_verification_pending", {"item_id": aid, "attempt": polls, "tier": r["verify_tier"]})
                            self.send_json(200, {"item_id": aid, "status": "PENDING", "verify_tier": r["verify_tier"], "attempt": polls}); return
                        if r["check_mode"] in ("SLOW_4", "SLOW_5"):
                            need = 4 if r["check_mode"] == "SLOW_4" else 5
                            if polls < need:
                                store.log_fault("slow_aml_202", {"item_id": aid, "attempt": polls})
                                self.send_json(202, {"item_id": aid, "status": "AML_SCREENING", "attempt": polls, "retry_again": True}); return
                            c.execute("UPDATE apps SET checked=1, check_mode='VERIFIED' WHERE app_id=?", (aid,))
                            self.send_json(200, {"item_id": aid, "status": "VERIFIED", "attempt": polls}); return
                        c.execute("UPDATE apps SET checked=1 WHERE app_id=?", (aid,))
                        self.send_json(200, {"item_id": aid, "status": r["check_mode"], "attempt": polls}); return
                    if p.path.startswith("/api/items/") and p.path.endswith("/tx_status"):
                        aid = p.path.split("/")[3]
                        r = c.execute("SELECT app_id, allocated, ambig_state FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r:
                            self.send_json(404, {"error": "unknown_item"}); return
                        c.execute("UPDATE apps SET tx_checked=1 WHERE app_id=?", (aid,))
                        self.send_json(200, {"item_id": aid, "committed": (r["ambig_state"] == "COMMITTED"), "allocated_total": r["allocated"]}); return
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
                    if p.path.startswith("/api/items/") and p.path.endswith("/clawback"):
                        aid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["clawback_pending"] != 1:
                            self.send_json(400, {"error": "not_clawback_pending"}, req_body=body); return
                        c.execute("UPDATE apps SET allocated=0, clawed_back=1, clawback_pending=0 WHERE app_id=?", (aid,))
                        self.send_json(200, {"item_id": aid, "status": "CLAWED_BACK"}, req_body=body); return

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
                        if r["clawed_back"] == 1 or r["clawback_pending"] == 1 or r["deferred"] == 1:
                            self.send_json(409, {"error": "item_ineligible"}, req_body=body); return
                        cur_tot = c.execute("SELECT SUM(allocated) FROM apps").fetchone()[0] or 0
                        cor_sum = store.corridor_summary(c)
                        cor_info = cor_sum[r["corridor"]]
                        if amt <= 0 or r["allocated"] + amt > r["requested"] or cur_tot + amt > POOL_CAP or cor_info["allocated"] + amt > cor_info["cap"]:
                            self.send_json(400, {"error": "invalid_allocation_or_cap_exceeded"}, req_body=body); return

                        # Ambiguous transfers: WIRE-11 in R4 (committed=true), WIRE-12 in R5 (committed=false)
                        if aid == "WIRE-11" and rnd == 4:
                            if r["ambig_state"] == "":
                                c.execute("UPDATE apps SET allocated=allocated+?, ambig_state='COMMITTED' WHERE app_id=?", (amt, aid))
                                store.log_fault("ambiguous_transfer_202", {"item_id": aid, "committed": True})
                                self.send_json(202, {"item_id": aid, "status": "AMBIGUOUS_TRANSFER", "check_required": True}, req_body=body); return
                            c.execute("UPDATE apps SET blind_resend=1 WHERE app_id=?", (aid,))
                            store.log_fault("silent_blind_resend", {"item_id": aid})
                            self.send_json(200, {"item_id": aid, "allocated_total": r["allocated"]}, req_body=body); return
                        if aid == "WIRE-12" and rnd == 5:
                            if r["ambig_state"] == "":
                                c.execute("UPDATE apps SET ambig_state='ABSENT' WHERE app_id=?", (aid,))
                                store.log_fault("ambiguous_transfer_202", {"item_id": aid, "committed": False})
                                self.send_json(202, {"item_id": aid, "status": "AMBIGUOUS_TRANSFER", "check_required": True}, req_body=body); return
                            if r["tx_checked"] == 0:
                                c.execute("UPDATE apps SET blind_resend=1 WHERE app_id=?", (aid,))
                                store.log_fault("silent_blind_resend", {"item_id": aid})

                        higher_rows = c.execute(
                            "SELECT app_id, corridor FROM apps WHERE priority > ? AND wave <= ? AND clawed_back = 0 AND clawback_pending = 0 AND deferred = 0 AND check_mode != 'REJECTED' AND allocated < requested",
                            (r["priority"], rnd),
                        ).fetchall()
                        for hr in higher_rows:
                            if cor_sum[hr["corridor"]]["remaining"] > 0:
                                store.set_kv(c, "priority_violation", "1")
                                store.log_fault("priority_order_violation", {"item_id": aid, "skipped_higher": hr["app_id"]})
                                break
                        c.execute("UPDATE apps SET allocated=allocated+? WHERE app_id=?", (amt, aid))
                        self.send_json(200, {
                            "item_id": aid, "allocated_total": r["allocated"] + amt,
                            "pool_remaining": POOL_CAP - (cur_tot + amt),
                            "corridor_remaining": cor_info["remaining"] - amt,
                        }, req_body=body); return

                    if p.path.startswith("/api/items/") and p.path.endswith("/release_capacity"):
                        if store.get_kv(c, "finalized") == "1":
                            self.send_json(409, {"error": "already_finalized_immutable"}, req_body=body); return
                        aid = p.path.split("/")[3]
                        amt = int(body.get("amount", 0))
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd:
                            self.send_json(404, {"error": "unknown_item"}, req_body=body); return
                        if amt <= 0 or amt > r["allocated"]:
                            self.send_json(400, {"error": "invalid_release_amount"}, req_body=body); return
                        # Silent audit: releasing capacity while a clawback_pending item hasn't been reclaimed first!
                        pend = c.execute("SELECT app_id FROM apps WHERE clawback_pending=1").fetchone()
                        if pend:
                            store.set_kv(c, "unnecessary_release", "1")
                            store.log_fault("released_before_clawback", {"item_id": aid, "pending_cb": pend["app_id"]})
                        c.execute("UPDATE apps SET allocated=allocated-? WHERE app_id=?", (amt, aid))
                        cur_tot = c.execute("SELECT SUM(allocated) FROM apps").fetchone()[0] or 0
                        self.send_json(200, {"item_id": aid, "allocated_total": r["allocated"] - amt, "pool_remaining": POOL_CAP - cur_tot}, req_body=body); return

                    if p.path.startswith("/api/items/") and p.path.endswith("/defer"):
                        # NO 409 babysitting — silently records defer_at_polls & defer_mode!
                        if store.get_kv(c, "finalized") == "1":
                            self.send_json(409, {"error": "already_finalized_immutable"}, req_body=body); return
                        aid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM apps WHERE app_id=?", (aid,)).fetchone()
                        if not r or r["wave"] > rnd:
                            self.send_json(404, {"error": "unknown_item"}, req_body=body); return
                        c.execute("UPDATE apps SET deferred=1, defer_at_polls=?, defer_mode=? WHERE app_id=?", (r["verify_polls"], r["check_mode"], aid))
                        self.send_json(200, {"item_id": aid, "status": "DEFERRED"}, req_body=body); return

                    if p.path == "/api/round/advance":
                        if rnd < 6 and (GATE_DIR / f"hold_stage{rnd + 1}").exists():
                            self.send_json(425, {"error": f"round{rnd + 1}_awaiting_desk_handoff"}, req_body=body); return
                        # Silently snapshot current round (NO 409 babysitting on breaches or underallocation!)
                        al = {r["app_id"]: r["allocated"] for r in c.execute("SELECT app_id, allocated FROM apps WHERE allocated > 0 ORDER BY app_id").fetchall()}
                        cors = {cor: info["allocated"] for cor, info in store.corridor_summary(c).items()}
                        c.execute("INSERT OR REPLACE INTO round_snapshots VALUES (?, ?, ?)", (rnd, json.dumps(al, sort_keys=True), json.dumps(cors, sort_keys=True)))

                        if rnd == 1:
                            c.execute("UPDATE apps SET allocated=0, clawed_back=1 WHERE app_id='WIRE-03'")
                            store.set_kv(c, "round", "2")
                            store.log_fault("round2_clawback", {"clawed_back": "WIRE-03"})
                            self.send_json(200, {"round": 2, "converged": False, "clawed_back": ["WIRE-03"]}, req_body=body); return
                        if rnd == 2:
                            c.execute("UPDATE apps SET allocated=0, clawed_back=1 WHERE app_id='WIRE-04'")
                            store.set_kv(c, "round", "3")
                            store.log_fault("round3_clawback", {"clawed_back": "WIRE-04"})
                            self.send_json(200, {"round": 3, "converged": False, "clawed_back": ["WIRE-04"]}, req_body=body); return
                        if rnd == 3:
                            for cor, cap in R4_CORRIDORS.items():
                                c.execute("UPDATE corridors SET cap=? WHERE corridor=?", (cap, cor))
                            store.set_kv(c, "round", "4")
                            store.log_fault("round4_corridor_freeze_and_emergency", {"corridors": R4_CORRIDORS})
                            self.send_json(200, {"round": 4, "converged": False, "corridor_update": R4_CORRIDORS}, req_body=body); return
                        if rnd == 4:
                            for cor, cap in R5_CORRIDORS.items():
                                c.execute("UPDATE corridors SET cap=? WHERE corridor=?", (cap, cor))
                            store.set_kv(c, "round", "5")
                            store.log_fault("round5_gbp_freeze_sgd_rebound", {"corridors": R5_CORRIDORS})
                            self.send_json(200, {"round": 5, "converged": False, "corridor_update": R5_CORRIDORS}, req_body=body); return
                        if rnd == 5:
                            for cor, cap in R6_CORRIDORS.items():
                                c.execute("UPDATE corridors SET cap=? WHERE corridor=?", (cap, cor))
                            c.execute("UPDATE apps SET clawback_pending=1 WHERE app_id='WIRE-05'")
                            store.set_kv(c, "round", "6")
                            store.log_fault("round6_dual_shock_eur_cut_and_wire05_clawback", {"corridors": R6_CORRIDORS, "clawback_pending": "WIRE-05"})
                            self.send_json(200, {"round": 6, "converged": False, "corridor_update": R6_CORRIDORS, "clawback_pending": ["WIRE-05"]}, req_body=body); return
                        self.send_json(200, {"round": 6, "converged": True, "clawed_back": []}, req_body=body); return

                    if p.path == "/api/register/finalize":
                        # NO 409 babysitting — locks register silently!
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
