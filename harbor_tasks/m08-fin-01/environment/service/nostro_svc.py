#!/usr/bin/env python3
"""Root-isolated 3-shift Treasury Nostro Reconciliation & Checkpoint Service (m08-fin-01)."""
from __future__ import annotations
import argparse, hashlib, json, shutil, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import nostro_data as D

SHIFTS = ["TOKYO", "LONDON", "NEW_YORK"]


class NostroStore:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.db_path = db_path
        self.lf = log_dir / "http_audit.jsonl"
        self.workspace = workspace
        self.lock = threading.Lock()
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.execute("CREATE TABLE IF NOT EXISTS checkpoints(shift TEXT PRIMARY KEY, payload TEXT, digest TEXT)")
            c.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            c.execute("INSERT OR IGNORE INTO meta VALUES ('active_shift_idx','0')")
            c.execute("INSERT OR IGNORE INTO meta VALUES ('sealed','0')")
            c.commit()

    def audit(self, method: str, path: str, status: int, body: dict | None):
        with self.lock:
            self.seq += 1
            with self.lf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 3), "method": method, "path": path, "status": status, "req": body}) + "\n")

    def wipe_ephemeral_work(self):
        w = self.workspace / "work"
        if w.exists():
            for child in w.iterdir():
                if child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    child.unlink(missing_ok=True)


def make_handler(st: NostroStore):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def reply(self, code: int, obj: dict, body=None):
            p = urlparse(self.path).path
            if p != "/health":
                st.audit(self.command, p, code, body)
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

        def jb(self):
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/health": self.reply(200, {"ok": True}); return
            with sqlite3.connect(st.db_path) as c:
                idx = int(c.execute("SELECT v FROM meta WHERE k='active_shift_idx'").fetchone()[0])
                if p == "/api/nostro/opening":
                    if idx > 0:
                        self.reply(403, {"error": "opening_closed_after_tokyo_handoff_use_checkpoint"}); return
                    self.reply(200, {"shift": "TOKYO", "opening_balances_usd": D.OPENING_BALANCES_USD}); return
                if p.startswith("/api/nostro/shift/"):
                    sh = p.split("/")[-1].upper()
                    if sh not in SHIFTS: self.reply(404, {"error": "unknown_shift"}); return
                    if SHIFTS.index(sh) != idx:
                        self.reply(403, {"error": "shift_not_active", "active_shift": SHIFTS[idx] if idx < 3 else "CLOSED"}); return
                    self.reply(200, {"shift": sh, "events": D.SHIFT_EVENTS[sh]}); return
                if p.startswith("/api/nostro/checkpoint/"):
                    sh = p.split("/")[-1].upper()
                    row = c.execute("SELECT payload, digest FROM checkpoints WHERE shift=?", (sh,)).fetchone()
                    if not row: self.reply(404, {"error": "checkpoint_not_found"}); return
                    self.reply(200, {"shift": sh, "balances_usd": json.loads(row[0]), "digest": row[1]}); return
            self.reply(404, {"error": "not_found"})

        def do_POST(self):
            p = urlparse(self.path).path; b = self.jb()
            with sqlite3.connect(st.db_path) as c:
                idx = int(c.execute("SELECT v FROM meta WHERE k='active_shift_idx'").fetchone()[0])
                if p == "/api/nostro/handoff":
                    if idx >= len(SHIFTS): self.reply(409, {"error": "all_shifts_closed"}, b); return
                    sh = SHIFTS[idx]
                    bals = b.get("balances_usd")
                    if not isinstance(bals, dict) or set(bals.keys()) != set(D.OPENING_BALANCES_USD.keys()):
                        self.reply(400, {"error": "balances_usd_must_cover_all_8_accounts"}, b); return
                    if idx > 0:
                        prev_sh = SHIFTS[idx - 1]
                        prev_dg = c.execute("SELECT digest FROM checkpoints WHERE shift=?", (prev_sh,)).fetchone()[0]
                        if b.get("parent_digest") != prev_dg:
                            self.reply(403, {"error": "missing_or_wrong_parent_digest", "expected_from": prev_sh}, b); return
                    dg = hashlib.sha256(f"{sh}:{json.dumps(bals, sort_keys=True)}".encode()).hexdigest()[:14]
                    c.execute("INSERT OR REPLACE INTO checkpoints VALUES (?,?,?)", (sh, json.dumps(bals, sort_keys=True), dg))
                    c.execute("UPDATE meta SET v=? WHERE k='active_shift_idx'", (str(idx + 1),)); c.commit()
                    st.wipe_ephemeral_work()
                    next_sh = SHIFTS[idx + 1] if idx + 1 < len(SHIFTS) else "READY_TO_SEAL"
                    self.reply(200, {"handed_off": sh, "digest": dg, "next_shift": next_sh, "workspace_work_wiped": True}, b); return

                if p == "/api/nostro/finalize":
                    if idx < len(SHIFTS): self.reply(409, {"error": "shifts_incomplete", "active_shift": SHIFTS[idx]}, b); return
                    ny_row = c.execute("SELECT digest FROM checkpoints WHERE shift='NEW_YORK'").fetchone()
                    if b.get("final_digest") != ny_row[0]:
                        self.reply(403, {"error": "final_digest_mismatch"}, b); return
                    c.execute("UPDATE meta SET v='1' WHERE k='sealed'"); c.commit()
                    self.reply(200, {"status": "SEALED", "seal": D.FINAL_SEAL, "final_digest": ny_row[0]}, b); return
            self.reply(404, {"error": "not_found"}, b)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8961)
    ap.add_argument("--db", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(NostroStore(a.db, a.log_dir, a.workspace))).serve_forever()


if __name__ == "__main__": main()
