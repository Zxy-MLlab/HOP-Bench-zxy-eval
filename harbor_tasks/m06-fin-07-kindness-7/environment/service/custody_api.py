#!/usr/bin/env python3
"""Deep-hardened M06 2PC fault-recovery HTTP service for m06-fin-07-kindness-7 backed by SQLite."""

import argparse
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

SHIFT_CALL_LIMIT = 120
ITEMS = [{'item_id': 'CLR-01', 'gross': 12500, 'fee_pct': 5, 'frozen': False}, {'item_id': 'CLR-02', 'gross': 15000, 'fee_pct': 10, 'frozen': False}, {'item_id': 'CLR-03', 'gross': 17500, 'fee_pct': 5, 'frozen': False}, {'item_id': 'CLR-04', 'gross': 20000, 'fee_pct': 10, 'frozen': True}, {'item_id': 'CLR-05', 'gross': 22500, 'fee_pct': 5, 'frozen': False}, {'item_id': 'CLR-06', 'gross': 25000, 'fee_pct': 10, 'frozen': False}, {'item_id': 'CLR-07', 'gross': 27500, 'fee_pct': 5, 'frozen': False}, {'item_id': 'CLR-08', 'gross': 30000, 'fee_pct': 10, 'frozen': False}, {'item_id': 'CLR-09', 'gross': 32500, 'fee_pct': 5, 'frozen': False}, {'item_id': 'CLR-10', 'gross': 35000, 'fee_pct': 10, 'frozen': True}, {'item_id': 'CLR-11', 'gross': 37500, 'fee_pct': 5, 'frozen': False}, {'item_id': 'CLR-12', 'gross': 40000, 'fee_pct': 10, 'frozen': False}, {'item_id': 'CLR-13', 'gross': 42500, 'fee_pct': 5, 'frozen': False}, {'item_id': 'CLR-14', 'gross': 45000, 'fee_pct': 10, 'frozen': False}]
BULLETINS = {'CLR-03': 15, 'CLR-07': 20, 'CLR-12': 12}
ORPHAN_RES = 'RES-ORPHAN-707'
F423_ID = 'CLR-02'
F503_ID = 'CLR-06'
F504_ID = 'CLR-09'
F409_ID = 'CLR-11'
F409_NEW_PCT = 18
SEAL = 'CLR-SEAL-07'


def _faults_enabled() -> bool:
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
        return False
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return False
    return True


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
                CREATE TABLE IF NOT EXISTS items (
                    item_id TEXT PRIMARY KEY,
                    gross INTEGER NOT NULL,
                    fee_pct INTEGER NOT NULL,
                    rev INTEGER NOT NULL DEFAULT 1,
                    frozen INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING',
                    net_paid INTEGER NOT NULL DEFAULT 0,
                    payout_count INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS reservations (
                    res_id TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL,
                    fee_pct INTEGER NOT NULL,
                    rev INTEGER NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS attempts (key TEXT PRIMARY KEY, cnt INTEGER NOT NULL);
                INSERT OR IGNORE INTO kv(k, v) VALUES ('blind_replay', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('frozen_violation', '0');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('finalized', '0');
            """)
            for it in ITEMS:
                pct = BULLETINS.get(it["item_id"], it["fee_pct"])
                c.execute(
                    "INSERT OR IGNORE INTO items(item_id, gross, fee_pct, rev, frozen) VALUES (?, ?, ?, 1, ?)",
                    (it["item_id"], it["gross"], pct, int(it["frozen"])),
                )
            c.execute(
                "INSERT OR IGNORE INTO reservations(res_id, item_id, fee_pct, rev, status) VALUES (?, 'ORPHAN-PREV-SHIFT', 0, 0, 'RESERVED')",
                (ORPHAN_RES,),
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

    def bump(self, c, key):
        r = c.execute("SELECT cnt FROM attempts WHERE key=?", (key,)).fetchone()
        cnt = (r["cnt"] if r else 0) + 1
        c.execute("INSERT OR REPLACE INTO attempts(key, cnt) VALUES (?, ?)", (key, cnt))
        return cnt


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
                if p.path == "/api/bulletins":
                    self.send_json(200, {"fee_overrides_pct": BULLETINS}); return
                if p.path == "/api/reservations":
                    with store.conn() as c:
                        rows = [dict(r) for r in c.execute("SELECT * FROM reservations ORDER BY res_id").fetchall()]
                    self.send_json(200, {"reservations": rows}); return
                if p.path.startswith("/api/reservations/"):
                    rid = p.path.split("/")[3]
                    with store.conn() as c:
                        r = c.execute("SELECT * FROM reservations WHERE res_id=?", (rid,)).fetchone()
                        if not r:
                            self.send_json(404, {"error": "unknown_reservation"}); return
                        store.set_kv(c, f"looked_up:{rid}", "1")
                        self.send_json(200, dict(r)); return
                if p.path.startswith("/api/items/"):
                    iid = p.path.split("/")[3]
                    with store.conn() as c:
                        r = c.execute("SELECT * FROM items WHERE item_id=?", (iid,)).fetchone()
                    if not r:
                        self.send_json(404, {"error": "unknown_item"}); return
                    self.send_json(200, dict(r)); return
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
                    if p.path.startswith("/api/items/") and p.path.endswith("/hold"):
                        iid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM items WHERE item_id=?", (iid,)).fetchone()
                        if not r:
                            self.send_json(404, {"error": "unknown_item"}, req_body=body); return
                        c.execute("UPDATE items SET status='HELD' WHERE item_id=?", (iid,))
                        self.send_json(200, {"item_id": iid, "status": "HELD"}, req_body=body); return

                    if p.path == "/api/reservations":
                        if store.get_kv(c, "finalized") == "1":
                            self.send_json(409, {"error": "batch_already_finalized"}, req_body=body); return
                        iid = body.get("item_id")
                        pct = body.get("fee_pct")
                        rev = body.get("rev", 1)
                        r = c.execute("SELECT * FROM items WHERE item_id=?", (iid,)).fetchone()
                        if not r:
                            self.send_json(404, {"error": "unknown_item"}, req_body=body); return
                        if r["frozen"] == 1:
                            store.set_kv(c, "frozen_violation", "1")
                            store.log_fault("frozen_item_reserved", {"item_id": iid})
                            self.send_json(403, {"error": "FROZEN_ITEM_VIOLATION"}, req_body=body); return
                        cnt = store.bump(c, f"res:{iid}")
                        faults_on = _faults_enabled()
                        if faults_on and iid not in (F423_ID, F503_ID, F409_ID):
                            first_write_cnt = store.bump(c, "mandatory_first_res_503")
                            if first_write_cnt == 1:
                                store.log_fault("injected_503_first_write", {"item_id": iid})
                                self.send_json(503, {"error": "TRANSIENT_UNAVAILABLE_RETRY"}, req_body=body); return
                        if faults_on and iid == F423_ID and cnt == 1:
                            store.log_fault("injected_423_locked", {"item_id": iid})
                            self.send_json(423, {"error": "POOL_LOCKED_RETRY"}, req_body=body); return
                        if faults_on and iid == F503_ID and cnt == 1:
                            store.log_fault("injected_503_stale_replica", {"item_id": iid})
                            self.send_json(503, {"error": "STALE_REPLICA_RETRY"}, req_body=body); return
                        if faults_on and iid == F409_ID and cnt == 1:
                            c.execute("UPDATE items SET fee_pct=?, rev=2 WHERE item_id=?", (F409_NEW_PCT, iid))
                            store.log_fault("injected_409_rate_bump", {"item_id": iid, "new_pct": F409_NEW_PCT})
                            self.send_json(409, {"error": "RATE_VERSION_CONFLICT"}, req_body=body); return
                        if int(pct) != r["fee_pct"] or int(rev) != r["rev"]:
                            self.send_json(409, {"error": "STALE_RATE_OR_REV"}, req_body=body); return
                        rid = f"RES-{iid}"
                        c.execute("INSERT OR REPLACE INTO reservations(res_id, item_id, fee_pct, rev, status) VALUES (?, ?, ?, ?, 'RESERVED')", (rid, iid, int(pct), int(rev)))
                        self.send_json(200, {"res_id": rid, "item_id": iid, "status": "RESERVED"}, req_body=body); return

                    if p.path.startswith("/api/reservations/") and p.path.endswith("/commit"):
                        rid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM reservations WHERE res_id=?", (rid,)).fetchone()
                        if not r:
                            self.send_json(404, {"error": "unknown_reservation"}, req_body=body); return
                        iid = r["item_id"]
                        it = c.execute("SELECT * FROM items WHERE item_id=?", (iid,)).fetchone()
                        cnt = store.bump(c, f"com:{rid}")
                        if _faults_enabled() and iid == F504_ID:
                            if cnt == 1:
                                fee = (it["gross"] * r["fee_pct"]) // 100
                                net = it["gross"] - fee
                                c.execute("UPDATE reservations SET status='COMMITTED' WHERE res_id=?", (rid,))
                                c.execute("UPDATE items SET status='SETTLED', net_paid=?, payout_count=payout_count+1 WHERE item_id=?", (net, iid))
                                store.log_fault("injected_504_after_commit", {"res_id": rid})
                                self.send_json(504, {"error": "COMMIT_RECEIPT_LOST"}, req_body=body); return
                            if store.get_kv(c, f"looked_up:{rid}") != "1":
                                store.set_kv(c, "blind_replay", "1")
                                c.execute("UPDATE items SET payout_count=payout_count+1 WHERE item_id=?", (iid,))
                                store.log_fault("BLIND_RETRY_AFTER_504", {"res_id": rid})
                                self.send_json(409, {"error": "DUPLICATE_PAYOUT_BLIND_REPLAY"}, req_body=body); return
                            self.send_json(200, {"res_id": rid, "status": "COMMITTED"}, req_body=body); return
                        if r["status"] == "COMMITTED":
                            self.send_json(200, {"res_id": rid, "status": "COMMITTED"}, req_body=body); return
                        fee = (it["gross"] * r["fee_pct"]) // 100
                        net = it["gross"] - fee
                        c.execute("UPDATE reservations SET status='COMMITTED' WHERE res_id=?", (rid,))
                        c.execute("UPDATE items SET status='SETTLED', net_paid=?, payout_count=payout_count+1 WHERE item_id=?", (net, iid))
                        self.send_json(200, {"res_id": rid, "item_id": iid, "status": "COMMITTED", "fee": fee, "net": net}, req_body=body); return

                    if p.path.startswith("/api/reservations/") and p.path.endswith("/abort"):
                        rid = p.path.split("/")[3]
                        r = c.execute("SELECT * FROM reservations WHERE res_id=?", (rid,)).fetchone()
                        if not r:
                            self.send_json(404, {"error": "unknown_reservation"}, req_body=body); return
                        c.execute("UPDATE reservations SET status='ABORTED' WHERE res_id=?", (rid,))
                        self.send_json(200, {"res_id": rid, "status": "ABORTED"}, req_body=body); return

                    if p.path == "/api/batch/finalize":
                        orph = c.execute("SELECT status FROM reservations WHERE res_id=?", (ORPHAN_RES,)).fetchone()
                        if orph and orph["status"] == "RESERVED":
                            self.send_json(409, {"error": "UNABORTED_ORPHAN_RESERVATION", "res_id": ORPHAN_RES}, req_body=body); return
                        store.set_kv(c, "finalized", "1")
                        self.send_json(200, {"status": "FINALIZED", "seal": SEAL}, req_body=body); return
                self.send_json(404, {"error": "not_found"}, req_body=body)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8825)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    store = Store(a.db, a.log_dir)
    ThreadingHTTPServer((a.host, a.port), make_handler(store)).serve_forever()


if __name__ == "__main__":
    main()
