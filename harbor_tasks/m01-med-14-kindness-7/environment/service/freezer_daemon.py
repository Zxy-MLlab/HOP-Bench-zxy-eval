#!/usr/bin/env python3
"""Root-isolated SQLite cold-chain freezer daemon (m01-med-14-kindness-7)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

class FreezerDaemon:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db = state_dir / "freezer.db"
        self.lf = log_dir / "cli_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)

    def audit(self, action: str, ok: bool, info: dict):
        seq = sum(1 for _ in self.lf.open("r", encoding="utf-8")) + 1 if self.lf.exists() else 1
        with self.lf.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": seq, "ts": round(time.time(), 3), "action": action, "ok": ok, "info": info}) + "\n")

    def dispatch(self, act: str, rack: str = "", delta: int = 0) -> tuple[int, dict]:
        with self.lock, sqlite3.connect(self.db) as c:
            step = int(c.execute("SELECT v FROM meta WHERE k='step'").fetchone()[0]) + 1
            budget = int(c.execute("SELECT v FROM meta WHERE k='budget'").fetchone()[0])
            c.execute("UPDATE meta SET v=? WHERE k='step'", (str(step),)); c.commit()
            if step > budget:
                self.audit(act, False, {"error": "budget_exceeded"})
                return 429, {"error": "budget_exceeded"}

            if act == "inspect":
                rows = [{"rack_id": r[0], "capacity": r[1], "allocated": r[2], "target": r[3], "deficit": r[3] - r[2]}
                        for r in c.execute("SELECT rack_id, capacity, allocated, target FROM racks ORDER BY rack_id").fetchall()]
                self.audit("inspect", True, {"total_deficit": sum(r["deficit"] for r in rows)})
                return 200, {"racks": rows, "total_deficit": sum(r["deficit"] for r in rows)}

            if act == "allocate":
                row = c.execute("SELECT allocated, target FROM racks WHERE rack_id=?", (rack,)).fetchone()
                if not row:
                    self.audit("allocate", False, {"error": "unknown_rack"})
                    return 404, {"error": "unknown_rack"}
                cur, tgt = row
                if delta <= 0 or delta > 15:
                    self.audit("allocate", False, {"error": "max_batch_delta_is_15"})
                    return 400, {"error": "max_batch_delta_is_15"}
                if cur + delta > tgt:
                    ov = int(c.execute("SELECT v FROM meta WHERE k='overshoot'").fetchone()[0]) + 1
                    c.execute("UPDATE meta SET v=? WHERE k='overshoot'", (str(ov),)); c.commit()
                    self.audit("allocate", False, {"error": "rack_overshoot", "rack": rack})
                    return 409, {"error": "rack_overshoot"}
                c.execute("UPDATE racks SET allocated=? WHERE rack_id=?", (cur + delta, rack)); c.commit()
                rem = sum(r[1] - r[0] for r in c.execute("SELECT allocated, target FROM racks").fetchall())
                self.audit("allocate", True, {"rack": rack, "new_allocated": cur + delta, "total_deficit": rem})
                return 200, {"rack": rack, "allocated": cur + delta, "target": tgt, "total_deficit": rem}

            if act == "lock":
                rem = sum(r[1] - r[0] for r in c.execute("SELECT allocated, target FROM racks").fetchall())
                if rem != 0:
                    self.audit("lock", False, {"error": "unconverged_deficit", "deficit": rem})
                    return 409, {"error": "unconverged_deficit"}
                c.execute("UPDATE meta SET v='1' WHERE k='locked'"); c.commit()
                self.audit("lock", True, {"lock_code": "COLD-SQL-14"})
                return 200, {"status": "LOCKED", "lock_code": "COLD-SQL-14"}
            return 400, {"error": "unknown_action"}


def make_h(d: FreezerDaemon):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): return
        def send_j(self, code: int, obj: dict):
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path == "/health": self.send_j(200, {"ok": True}); return
            self.send_j(404, {"error": "not_found"})
        def do_POST(self):
            if self.path == "/cmd":
                n = int(self.headers.get("Content-Length", "0"))
                b = json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}
                code, res = d.dispatch(b.get("act", ""), b.get("rack", ""), int(b.get("delta", 0)))
                self.send_j(code, res); return
            self.send_j(404, {"error": "not_found"})
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8952)
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(FreezerDaemon(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__": main()
