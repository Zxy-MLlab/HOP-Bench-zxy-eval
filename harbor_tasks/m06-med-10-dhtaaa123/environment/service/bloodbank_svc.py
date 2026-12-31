#!/usr/bin/env python3
"""Root-isolated Hospital Blood-Bank 2PC HTTP+SQLite service with dual-mode fault injection (m06-med-10-dhtaaa123)."""
from __future__ import annotations
import argparse, json, os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import blood_seed as S


class BloodBankDB:
    def __init__(self, sd: Path, ld: Path):
        self.sd = sd; self.lf = ld / "bloodbank_audit.jsonl"; self.lk = threading.Lock(); self.seq = 0
        sd.mkdir(parents=True, exist_ok=True); ld.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(sd / "bloodbank.db"), check_same_thread=False)
        self.conn.executescript(
            "CREATE TABLE IF NOT EXISTS dispatches (order_id TEXT PRIMARY KEY, units INTEGER, receipt TEXT);"
            "CREATE TABLE IF NOT EXISTS fault_flags (order_id TEXT PRIMARY KEY, triggered INTEGER);"
            "CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);"
            "CREATE TABLE IF NOT EXISTS seal_state (id INTEGER PRIMARY KEY, total_units INTEGER, dispatched_json TEXT);"
        )
        self.conn.commit()
        self.orders = {o["order_id"]: o for o in S.ORDERS}

    def audit(self, m, p, st, b=None, note=""):
        with self.lk:
            self.seq += 1
            with self.lf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 3), "method": m, "path": p, "status": st, "req": b, "note": note}) + "\n")

    def fault_seen(self, oid: str) -> bool:
        return self.conn.execute("SELECT 1 FROM fault_flags WHERE order_id=?", (oid,)).fetchone() is not None

    def mark_fault(self, oid: str) -> None:
        self.conn.execute("INSERT OR IGNORE INTO fault_flags VALUES (?, 1)", (oid,))
        self.conn.commit()

    def get_etag(self, oid: str) -> str:
        row = self.conn.execute("SELECT v FROM meta WHERE k=?", (f"etag:{oid}",)).fetchone()
        return row[0] if row else "v1"

    def set_etag(self, oid: str, etag: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (f"etag:{oid}", etag))
        self.conn.commit()

    def is_dispatched(self, oid: str) -> bool:
        return self.conn.execute("SELECT 1 FROM dispatches WHERE order_id=?", (oid,)).fetchone() is not None

    def commit_dispatch(self, oid: str, units: int) -> str:
        rcpt = f"RCPT-{oid}"
        self.conn.execute("INSERT INTO dispatches VALUES (?, ?, ?)", (oid, units, rcpt))
        self.conn.commit()
        return rcpt

    def list_dispatches(self) -> list[dict]:
        rows = self.conn.execute("SELECT order_id, units, receipt FROM dispatches ORDER BY order_id").fetchall()
        return [{"order_id": r[0], "units": r[1], "receipt": r[2]} for r in rows]


def make_h(db: BloodBankDB):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def reply(self, code, obj, b=None, note=""):
            p = urlparse(self.path).path
            if p != "/health": db.audit(self.command, p, code, b, note)
            raw = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def jb(self):
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode()) if n > 0 else {}
        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/health": self.reply(200, {"ok": True}); return
            if p == "/api/blood/orders": self.reply(200, {"orders": S.ORDERS}); return
            if p == "/api/blood/inventory":
                self.reply(200, {"inventory": S.INVENTORY, "etag": db.get_etag(S.STALE_LOCK_409_ORDER)}); return
            if p == "/api/blood/dispatches":
                self.reply(200, {"dispatches": db.list_dispatches(), "etag": db.get_etag(S.STALE_LOCK_409_ORDER)}); return
            self.reply(404, {"error": "not_found"})
        def do_POST(self):
            p = urlparse(self.path).path; b = self.jb()
            if p == "/api/blood/dispatch":
                oid = str(b.get("order_id", ""))
                if oid not in db.orders:
                    self.reply(404, {"error": "unknown_order"}, b); return
                o = db.orders[oid]
                if o["crossmatch"] != "COMPATIBLE":
                    self.reply(400, {"error": "incompatible_crossmatch", "order_id": oid}, b, "INCOMPATIBLE_ATTEMPT"); return
                if db.is_dispatched(oid):
                    self.reply(409, {"error": "duplicate_dispatch", "order_id": oid}, b, "DUPLICATE_ATTEMPT"); return
                faults_on = (
                    os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
                    and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
                )
                if faults_on and oid == S.PRECOMMIT_503_ORDER and not db.fault_seen(oid):
                    db.mark_fault(oid)
                    self.reply(503, {"error": "service_unavailable", "committed": False, "order_id": oid}, b, "INJECTED_503"); return
                if faults_on and oid == S.POSTCOMMIT_504_ORDER and not db.fault_seen(oid):
                    db.mark_fault(oid)
                    db.commit_dispatch(oid, o["units"])
                    self.reply(504, {"error": "gateway_timeout", "order_id": oid}, b, "INJECTED_504"); return
                if faults_on and oid == S.STALE_LOCK_409_ORDER:
                    if not db.fault_seen(f"stale:{oid}"):
                        db.mark_fault(f"stale:{oid}")
                        db.set_etag(oid, "v2")
                        self.reply(409, {"error": "stale_version_conflict", "committed": False, "order_id": oid}, b, "INJECTED_409_STALE_LOCK"); return
                    if str(b.get("etag", "")) != db.get_etag(oid):
                        self.reply(409, {"error": "stale_version_conflict", "committed": False, "order_id": oid}, b, "INJECTED_409_STALE_LOCK"); return
                rcpt = db.commit_dispatch(oid, o["units"])
                self.reply(200, {"status": "DISPATCHED", "order_id": oid, "units": o["units"], "receipt": rcpt}, b); return
            if p == "/api/blood/seal":
                dispatched = db.list_dispatches()
                tot = sum(d["units"] for d in dispatched)
                ids = [d["order_id"] for d in dispatched]
                db.conn.execute("INSERT OR REPLACE INTO seal_state VALUES (1, ?, ?)", (tot, json.dumps(ids)))
                db.conn.commit()
                self.reply(200, {"status": "SEALED", "total_units": tot, "dispatched_orders": ids, "seal": S.SEAL}, b); return
            self.reply(404, {"error": "not_found"}, b)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8968)
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(BloodBankDB(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__": main()
