#!/usr/bin/env python3
"""Root-isolated 2PC Clearinghouse with dual pre/post-commit fault injection (m06-fin-01)."""
from __future__ import annotations
import argparse, hashlib, json, os, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import clearing_batch as B


def _faults_enabled() -> bool:
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
        return False
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return False
    return True


class ClearingDB:
    def __init__(self, db_p: Path, log_dir: Path):
        self.db_p = db_p
        self.lf = log_dir / "http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        db_p.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_p) as c:
            c.execute("CREATE TABLE IF NOT EXISTS reservations(tx_id TEXT PRIMARY KEY, res_tok TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS commits(tx_id TEXT PRIMARY KEY, commit_count INT)")
            c.execute("CREATE TABLE IF NOT EXISTS fired_faults(key TEXT PRIMARY KEY)")
            c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            c.execute("INSERT OR IGNORE INTO meta VALUES ('closed','0')")
            c.commit()

    def audit(self, m: str, path: str, st: int, body=None):
        with self.lock:
            self.seq += 1
            with self.lf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 3), "method": m, "path": path, "status": st, "req": body}) + "\n")


def make_handler(cdb: ClearingDB):
    tx_map = {t["tx_id"]: t for t in B.TRANSFERS}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def reply(self, code: int, obj: dict, body=None):
            p = urlparse(self.path).path
            if p != "/health": cdb.audit(self.command, p, code, body)
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

        def jb(self):
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/health": self.reply(200, {"ok": True}); return
            if p == "/api/clearing/batch":
                with sqlite3.connect(cdb.db_p) as c:
                    etags = {k.split(":", 1)[1]: v for k, v in c.execute("SELECT k, v FROM meta WHERE k LIKE 'etag:%'").fetchall()}
                self.reply(200, {"transfers": [{**t, "etag": etags.get(t["tx_id"], "v1")} for t in B.TRANSFERS]}); return
            if p.startswith("/api/clearing/status/"):
                tx = p.split("/")[-1]
                with sqlite3.connect(cdb.db_p) as c:
                    res = c.execute("SELECT res_tok FROM reservations WHERE tx_id=?", (tx,)).fetchone()
                    cm = c.execute("SELECT commit_count FROM commits WHERE tx_id=?", (tx,)).fetchone()
                    et = c.execute("SELECT v FROM meta WHERE k=?", (f"etag:{tx}",)).fetchone()
                self.reply(200, {"tx_id": tx, "reserved": bool(res), "committed": bool(cm), "commit_count": cm[0] if cm else 0, "etag": et[0] if et else "v1"}); return
            if p == "/api/clearing/ledger":
                with sqlite3.connect(cdb.db_p) as c:
                    rows = c.execute("SELECT tx_id, commit_count FROM commits ORDER BY tx_id").fetchall()
                self.reply(200, {"settled": [{"tx_id": r[0], "commit_count": r[1]} for r in rows]}); return
            self.reply(404, {"error": "not_found"})

        def do_POST(self):
            p = urlparse(self.path).path; b = self.jb()
            with sqlite3.connect(cdb.db_p) as c:
                if p == "/api/clearing/reserve":
                    tx = b.get("tx_id", "")
                    if tx not in tx_map: self.reply(404, {"error": "unknown_tx"}, b); return
                    tok = "RES-" + hashlib.sha256(f"m06f01:{tx}".encode()).hexdigest()[:10]
                    c.execute("INSERT OR REPLACE INTO reservations VALUES (?,?)", (tx, tok)); c.commit()
                    self.reply(200, {"tx_id": tx, "reservation_token": tok}, b); return

                if p == "/api/clearing/commit":
                    tx = b.get("tx_id", ""); tok = b.get("reservation_token", "")
                    if tx not in tx_map: self.reply(404, {"error": "unknown_tx"}, b); return
                    row = c.execute("SELECT res_tok FROM reservations WHERE tx_id=?", (tx,)).fetchone()
                    if not row or row[0] != tok:
                        self.reply(403, {"error": "valid_reservation_token_required"}, b); return
                    faults_enabled = _faults_enabled()
                    # Optimistic-lock 409 stale version/etag conflict (NOT committed; agent must refresh status/etag and resubmit)
                    if faults_enabled and tx in B.STALE_VERSION_FAULT_IDS:
                        if not c.execute("SELECT 1 FROM fired_faults WHERE key=?", (f"stale:{tx}",)).fetchone():
                            c.execute("INSERT INTO fired_faults VALUES (?)", (f"stale:{tx}",))
                            c.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (f"etag:{tx}", "v2"))
                            c.commit()
                            self.reply(409, {"error": "stale_version_conflict", "fault": "fault_stale_version_409", "expected_etag": "v2", "committed": False}, b); return
                        et_row = c.execute("SELECT v FROM meta WHERE k=?", (f"etag:{tx}",)).fetchone()
                        expected_etag = et_row[0] if et_row else "v2"
                        if b.get("etag") != expected_etag:
                            self.reply(409, {"error": "stale_version_conflict", "fault": "fault_stale_version_409", "expected_etag": expected_etag, "committed": False}, b); return
                    # Pre-commit transient 503 fault (NOT committed!)
                    if faults_enabled and tx in B.PRE_COMMIT_FAULT_IDS and not c.execute("SELECT 1 FROM fired_faults WHERE key=?", (f"pre:{tx}",)).fetchone():
                        c.execute("INSERT INTO fired_faults VALUES (?)", (f"pre:{tx}",)); c.commit()
                        self.reply(503, {"error": "transient_unavailable_503", "fault": "fault_pre_commit", "committed": False}, b); return
                    # Commit into SQLite
                    cur = c.execute("SELECT commit_count FROM commits WHERE tx_id=?", (tx,)).fetchone()
                    new_cnt = (cur[0] if cur else 0) + 1
                    c.execute("INSERT OR REPLACE INTO commits VALUES (?,?)", (tx, new_cnt))
                    # Post-commit no-reply fault (ALREADY committed!)
                    if faults_enabled and tx in B.POST_COMMIT_FAULT_IDS and not c.execute("SELECT 1 FROM fired_faults WHERE key=?", (f"post:{tx}",)).fetchone():
                        c.execute("INSERT INTO fired_faults VALUES (?)", (f"post:{tx}",)); c.commit()
                        self.reply(504, {"error": "Receipt unavailable (transport-after-commit timeout)", "fault": "fault_post_commit"}, b); return
                    c.commit()
                    self.reply(200, {"tx_id": tx, "status": "COMMITTED", "commit_count": new_cnt}, b); return

                if p == "/api/clearing/close":
                    cnt = c.execute("SELECT COUNT(*) FROM commits").fetchone()[0]
                    if cnt < len(B.TRANSFERS): self.reply(409, {"error": "unsettled_transfers", "settled": cnt}, b); return
                    c.execute("UPDATE meta SET v='1' WHERE k='closed'"); c.commit()
                    self.reply(200, {"status": "CLOSED", "seal": B.CLOSE_SEAL}, b); return
            self.reply(404, {"error": "not_found"}, b)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8963)
    ap.add_argument("--db", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(ClearingDB(a.db, a.log_dir))).serve_forever()


if __name__ == "__main__": main()
