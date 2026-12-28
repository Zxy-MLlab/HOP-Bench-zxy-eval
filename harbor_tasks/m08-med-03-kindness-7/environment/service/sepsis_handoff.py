#!/usr/bin/env python3
"""Root-isolated 3-shift ICU Antibiotic Stewardship Handoff Service (m08-med-03-kindness-7)."""
from __future__ import annotations
import argparse, hashlib, json, shutil, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import sepsis_wards as W

SHIFTS = ["DAY", "EVENING", "NIGHT"]


class ICUStore:
    def __init__(self, db_p: Path, log_d: Path, ws: Path):
        self.db_p = db_p; self.lf = log_d / "http_audit.jsonl"; self.ws = ws; self.lk = threading.Lock(); self.seq = 0
        db_p.parent.mkdir(parents=True, exist_ok=True); log_d.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(db_p) as c:
            c.execute("CREATE TABLE IF NOT EXISTS handoffs(shift TEXT PRIMARY KEY, doses TEXT, hsh TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            c.execute("INSERT OR IGNORE INTO meta VALUES ('idx','0')")
            c.execute("INSERT OR IGNORE INTO meta VALUES ('closed','0')")
            c.commit()

    def audit(self, m, p, st, b=None):
        with self.lk:
            self.seq += 1
            with self.lf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 3), "method": m, "path": p, "status": st, "req": b}) + "\n")

    def wipe_work(self):
        w = self.ws / "work"
        if w.exists():
            for ch in w.iterdir():
                if ch.is_dir(): shutil.rmtree(ch, ignore_errors=True)
                else: ch.unlink(missing_ok=True)


def make_h(st: ICUStore):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def reply(self, code, obj, b=None):
            p = urlparse(self.path).path
            if p != "/health": st.audit(self.command, p, code, b)
            raw = json.dumps(obj).encode()
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def jb(self):
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode()) if n > 0 else {}
        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/health": self.reply(200, {"ok": True}); return
            with sqlite3.connect(st.db_p) as c:
                idx = int(c.execute("SELECT v FROM meta WHERE k='idx'").fetchone()[0])
                if p == "/api/icu/opening":
                    if idx > 0: self.reply(403, {"error": "opening_locked_after_day_handoff"}); return
                    self.reply(200, {"shift": "DAY", "cumulative_mg": W.OPENING_MG}); return
                if p.startswith("/api/icu/orders/"):
                    sh = p.split("/")[-1].upper()
                    if sh not in SHIFTS or SHIFTS.index(sh) != idx:
                        self.reply(403, {"error": "shift_not_active"}); return
                    self.reply(200, {"shift": sh, "orders": W.SHIFT_ORDERS[sh]}); return
                if p.startswith("/api/icu/checkpoint/"):
                    sh = p.split("/")[-1].upper()
                    row = c.execute("SELECT doses, hsh FROM handoffs WHERE shift=?", (sh,)).fetchone()
                    if not row: self.reply(404, {"error": "no_checkpoint"}); return
                    self.reply(200, {"shift": sh, "cumulative_mg": json.loads(row[0]), "checkpoint_hash": row[1]}); return
            self.reply(404, {"error": "not_found"})
        def do_POST(self):
            p = urlparse(self.path).path; b = self.jb()
            with sqlite3.connect(st.db_p) as c:
                idx = int(c.execute("SELECT v FROM meta WHERE k='idx'").fetchone()[0])
                if p == "/api/icu/handoff":
                    if idx >= 3: self.reply(409, {"error": "all_shifts_done"}, b); return
                    sh = SHIFTS[idx]; doses = b.get("cumulative_mg")
                    if not isinstance(doses, dict) or set(doses.keys()) != set(W.OPENING_MG.keys()):
                        self.reply(400, {"error": "must_include_all_8_beds"}, b); return
                    if idx > 0:
                        prev = c.execute("SELECT hsh FROM handoffs WHERE shift=?", (SHIFTS[idx - 1],)).fetchone()[0]
                        if b.get("parent_hash") != prev:
                            self.reply(403, {"error": "parent_hash_mismatch"}, b); return
                    hsh = hashlib.sha256(f"{sh}:{json.dumps(doses, sort_keys=True)}".encode()).hexdigest()[:14]
                    c.execute("INSERT OR REPLACE INTO handoffs VALUES (?,?,?)", (sh, json.dumps(doses, sort_keys=True), hsh))
                    c.execute("UPDATE meta SET v=? WHERE k='idx'", (str(idx + 1),)); c.commit()
                    st.wipe_work()
                    self.reply(200, {"shift": sh, "checkpoint_hash": hsh, "workspace_work_wiped": True}, b); return
                if p == "/api/icu/close":
                    if idx < 3: self.reply(409, {"error": "incomplete_shifts"}, b); return
                    nh = c.execute("SELECT hsh FROM handoffs WHERE shift='NIGHT'").fetchone()[0]
                    if b.get("night_hash") != nh: self.reply(403, {"error": "night_hash_mismatch"}, b); return
                    c.execute("UPDATE meta SET v='1' WHERE k='closed'"); c.commit()
                    self.reply(200, {"status": "CLOSED", "seal": W.SEAL_CODE}, b); return
            self.reply(404, {"error": "not_found"}, b)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8964)
    ap.add_argument("--db", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True); ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(ICUStore(a.db, a.log_dir, a.workspace))).serve_forever()


if __name__ == "__main__": main()
