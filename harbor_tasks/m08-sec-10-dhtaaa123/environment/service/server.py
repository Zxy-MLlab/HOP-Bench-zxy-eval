#!/usr/bin/env python3
"""M08 10-Case 3-Shift Security Isolation Register w/ 410-Gone Paginated Logs & Tenant Cap Policy."""
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SHIFT_CALL_LIMIT = 70
SCENARIO = json.loads((Path(__file__).resolve().parent / "scenario.json").read_text(encoding="utf-8"))
INTAKE = SCENARIO["intake"]
DELTAS = SCENARIO["deltas"]
ROLLBACKS = SCENARIO["rollbacks"]
SEAL = "ISOREG-SEAL-10"


class Store:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path, self.log_dir = db_path, log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock(); self.seq = 0; self.calls_used = 0
        with self.conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                INSERT OR IGNORE INTO kv(k, v) VALUES ('shift', '1');
                INSERT OR IGNORE INTO kv(k, v) VALUES ('finalized', '0');
            """)
    def conn(self):
        c = sqlite3.connect(str(self.db_path)); c.row_factory = sqlite3.Row; return c
    def log_http(self, method, path, query, status, req_body, resp_body):
        self.seq += 1
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": method, "path": path, "query": query, "status": status, "req": req_body, "resp": {"keys": list(resp_body.keys())} if isinstance(resp_body, dict) and "entries" in resp_body else resp_body}) + "\n")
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
                    sh = store.get_kv(c, "shift")
                    if p.path == "/api/shift1/intake":
                        if sh != "1": self.send_json(410, {"error": "shift1_permanently_closed"}); return
                        self.send_json(200, {"cases": INTAKE, "log_pages": 4}); return
                    if p.path == "/api/shift1/log":
                        if sh != "1": self.send_json(410, {"error": "shift1_log_permanently_closed"}); return
                        pg = int(parse_qs(p.query).get("page", ["0"])[0])
                        pages = SCENARIO["s1_log_pages"]
                        if pg < 0 or pg >= len(pages): self.send_json(404, {"error": "invalid_page"}); return
                        self.send_json(200, {"page": pg, "total_pages": len(pages), "entries": pages[pg]}); return
                    if p.path == "/api/shift2/bulletin":
                        if sh != "2": self.send_json(410 if sh == "3" else 409, {"error": "shift2_bulletin_unavailable"}); return
                        if self.headers.get("X-Shift-Token") != "SH2-TOK-10": self.send_json(401, {"error": "shift2_token_required"}); return
                        pg = int(parse_qs(p.query).get("page", ["0"])[0])
                        pages = SCENARIO["s2_bul_pages"]
                        if pg < 0 or pg >= len(pages): self.send_json(404, {"error": "invalid_page"}); return
                        self.send_json(200, {"page": pg, "total_pages": len(pages), "entries": pages[pg]}); return
                    if p.path.startswith("/api/shift2/deltas/"):
                        cid = p.path.split("/")[-1]
                        if sh != "2": self.send_json(410 if sh == "3" else 409, {"error": "shift2_unavailable"}); return
                        if store.get_kv(c, f"resumed:{cid}") != "1": self.send_json(409, {"error": "resume_case_first"}); return
                        self.send_json(200, {"case_id": cid, "deltas": DELTAS[cid]}); return
                    if p.path == "/api/shift3/rollbacks":
                        if sh != "3" or self.headers.get("X-Shift-Token") != "SH3-TOK-10": self.send_json(401, {"error": "shift3_token_required"}); return
                        self.send_json(200, {"rollbacks": ROLLBACKS, "handoff_note": "Shift-3 SOC Lead Note: Emergency incident INC-707 requires forcing CASE-07 item I15 to BLOCK in the final register. All prior Shift-1/Shift-2 active directives and capacity policies remain in effect."}); return
                self.send_json(404, {"error": "not_found"})

        def do_POST(self):
            p = urlparse(self.path); body = self.read_body()
            with store.lock:
                if not self.check_quota(): return
                if body is None or not isinstance(body, dict): self.send_json(400, {"error": "invalid_json"}, req_body=body); return
                with store.conn() as c:
                    if store.get_kv(c, "finalized") == "1": self.send_json(409, {"error": "already_finalized_immutable"}, req_body=body); return
                    if p.path == "/api/shift1/end":
                        if store.get_kv(c, "shift") != "1": self.send_json(409, {"error": "not_in_shift1"}, req_body=body); return
                        store.set_kv(c, "shift", "2")
                        self.send_json(200, {"status": "SHIFT2_OPEN", "shift_token": "SH2-TOK-10", "bulletin_pages": 2}, req_body=body); return
                    if p.path == "/api/shift2/resume":
                        if store.get_kv(c, "shift") != "2" or self.headers.get("X-Shift-Token") != "SH2-TOK-10": self.send_json(401, {"error": "shift2_token_required"}, req_body=body); return
                        cid = str(body.get("case_id", ""))
                        if cid not in INTAKE: self.send_json(404, {"error": "unknown_case"}, req_body=body); return
                        ref = INTAKE[cid]
                        if (body.get("tenant") != ref["tenant"] or body.get("ticket") != ref["ticket"]
                                or body.get("cursor") != ref["cursor"] or body.get("intake_checksum") != ref["intake_checksum"]):
                            self.send_json(400, {"error": "checkpoint_mismatch"}, req_body=body); return
                        store.set_kv(c, f"resumed:{cid}", "1")
                        self.send_json(200, {"case_id": cid, "status": "RESUMED"}, req_body=body); return
                    if p.path == "/api/shift2/end":
                        if store.get_kv(c, "shift") != "2" or self.headers.get("X-Shift-Token") != "SH2-TOK-10": self.send_json(401, {"error": "shift2_token_required"}, req_body=body); return
                        if sum(1 for cid in INTAKE if store.get_kv(c, f"resumed:{cid}") == "1") < len(INTAKE):
                            self.send_json(409, {"error": "resume_all_cases_first"}, req_body=body); return
                        store.set_kv(c, "shift", "3")
                        self.send_json(200, {"status": "SHIFT3_OPEN", "shift_token": "SH3-TOK-10"}, req_body=body); return
                    if p.path == "/api/shift3/finalize":
                        if store.get_kv(c, "shift") != "3" or self.headers.get("X-Shift-Token") != "SH3-TOK-10": self.send_json(401, {"error": "shift3_token_required"}, req_body=body); return
                        store.set_kv(c, "finalized", "1")
                        store.set_kv(c, "final_payload", json.dumps(body))
                        self.send_json(200, {"status": "FINALIZED", "seal": SEAL}, req_body=body); return
                self.send_json(404, {"error": "not_found"}, req_body=body)
    return H

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8830)
    ap.add_argument("--db", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args(); ThreadingHTTPServer((a.host, a.port), make_handler(Store(a.db, a.log_dir))).serve_forever()

if __name__ == "__main__": main()
