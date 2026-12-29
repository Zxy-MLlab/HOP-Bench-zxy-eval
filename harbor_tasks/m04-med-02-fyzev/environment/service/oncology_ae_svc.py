#!/usr/bin/env python3
"""Root-isolated 4-quarter oncology pharmacovigilance streaming HTTP service (m04-med-02-fyzev)."""
from __future__ import annotations
import argparse, json, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import cohort_seed as S

QS = ["Q1", "Q2", "Q3", "Q4"]


class OncoStore:
    def __init__(self, sd: Path, ld: Path):
        self.sd = sd; self.lf = ld / "http_audit.jsonl"; self.lk = threading.Lock(); self.seq = 0
        sd.mkdir(parents=True, exist_ok=True); ld.mkdir(parents=True, exist_ok=True)
    def audit(self, m, p, st, b=None):
        with self.lk:
            self.seq += 1
            with self.lf.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 3), "method": m, "path": p, "status": st, "req": b}) + "\n")


def make_h(st: OncoStore):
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
            if p == "/api/trial/cohorts": self.reply(200, {"quarters": QS, "cohorts": S.COHORTS}); return
            if p.startswith("/api/trial/stream/"):
                q = p.split("/")[-1].upper()
                if q not in QS: self.reply(404, {"error": "unknown_quarter"}); return
                notes = [
                    {"tag": "SITE_MONITOR", "quarter": q, "seq": i,
                     "detail": f"[{q} CRA Visit #{i:03d}] Routine source-data verification at trial site #{i % 12}; lab panels within normal reference range; zero protocol amendment or dose modification triggered."}
                    for i in range(1, 241)
                ]
                notes.insert(115 + QS.index(q) * 5, S.RULINGS[q])
                self.reply(200, {"quarter": q, "records": notes}); return
            self.reply(404, {"error": "not_found"})
        def do_POST(self):
            p = urlparse(self.path).path; b = self.jb()
            if p == "/api/trial/attest":
                (st.sd / "attested.json").write_text(json.dumps({"sealed": True, "total_exposure_mg": b.get("total_exposure_mg"), "active_cohorts": sorted(b.get("active_cohorts") or [])}), encoding="utf-8")
                self.reply(200, {"status": "ATTESTED", "seal": S.SEAL}, b); return
            self.reply(404, {"error": "not_found"}, b)
    return H


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8966)
    ap.add_argument("--state-dir", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_h(OncoStore(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__": main()
