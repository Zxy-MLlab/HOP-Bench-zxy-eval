#!/usr/bin/env python3
"""M08 3-Stage 6x5 Clinical Archive Suppression w/ Paginated 410-Gone Audit Feeds & Longitudinal Lock."""
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

SHIFT_CALL_LIMIT = 55
SCENARIO = json.loads((Path(__file__).resolve().parent / "scenario.json").read_text(encoding="utf-8"))
DIGESTS = {1: "DIG-S1-8829", 2: "DIG-S2-8829", 3: "DIG-S3-8829"}
TOKENS = {2: "SESS-TOK-S2", 3: "SESS-TOK-S3", 4: "SESS-TOK-S4"}
SEAL = "CLINSUP-SEAL-08"


class Store:
    def __init__(self, db_path: Path, log_dir: Path):
        self.db_path, self.log_dir = db_path, log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock(); self.seq = 0; self.calls_used = 0
        with self.conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                INSERT OR IGNORE INTO kv(k, v) VALUES ('stage', '1');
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

        def check_auth(self, req_st, cur_st):
            if cur_st > req_st: self.send_json(410, {"error": f"stage_{req_st}_permanently_closed"}); return False
            if cur_st < req_st: self.send_json(409, {"error": f"stage_{req_st}_not_open_yet"}); return False
            if req_st > 1:
                if self.headers.get("X-Session-Token") != TOKENS[req_st] or self.headers.get("X-Prior-Digest") != DIGESTS[req_st - 1]:
                    self.send_json(401, {"error": "valid_token_and_prior_digest_required"}); return False
            return True

        def do_GET(self):
            p = urlparse(self.path)
            if p.path == "/health": self.send_json(200, {"status": "ok"}, skip_quota=True); return
            with store.lock:
                if not self.check_quota(): return
                with store.conn() as c:
                    st = int(store.get_kv(c, "stage"))
                    if p.path == "/api/stage/1":
                        if not self.check_auth(1, st): return
                        self.send_json(200, {"stage": 1, "rows": SCENARIO["rows"], "cols": SCENARIO["cols"], "cells": SCENARIO["s1_grid"], "feed_pages": 3}); return
                    if p.path == "/api/stage/2":
                        if not self.check_auth(2, st): return
                        self.send_json(200, {"stage": 2, "deltas": SCENARIO["s2_deltas"], "feed_pages": 3}); return
                    if p.path == "/api/stage/3":
                        if not self.check_auth(3, st): return
                        self.send_json(200, {"stage": 3, "deltas": SCENARIO["s3_deltas"], "feed_pages": 3}); return
                    if p.path.startswith("/api/stage/") and p.path.endswith("/feed"):
                        req_st = int(p.path.split("/")[3])
                        if not self.check_auth(req_st, st): return
                        pg = int(parse_qs(p.query).get("page", ["0"])[0])
                        pages = SCENARIO["feeds"].get(str(req_st), [])
                        if pg < 0 or pg >= len(pages): self.send_json(404, {"error": "invalid_page"}); return
                        self.send_json(200, {"stage": req_st, "page": pg, "total_pages": len(pages), "entries": pages[pg]}); return
                self.send_json(404, {"error": "not_found"})

        def do_POST(self):
            p = urlparse(self.path); body = self.read_body()
            with store.lock:
                if not self.check_quota(): return
                if body is None or not isinstance(body, dict): self.send_json(400, {"error": "invalid_json"}, req_body=body); return
                with store.conn() as c:
                    if store.get_kv(c, "finalized") == "1": self.send_json(409, {"error": "already_finalized_immutable"}, req_body=body); return
                    st = int(store.get_kv(c, "stage"))
                    if p.path == "/api/session/rollover":
                        if st >= 4: self.send_json(409, {"error": "no_more_rollovers"}, req_body=body); return
                        if st > 1 and self.headers.get("X-Session-Token") != TOKENS[st]:
                            self.send_json(401, {"error": "current_session_token_required"}, req_body=body); return
                        dig = DIGESTS[st]; nxt = st + 1
                        store.set_kv(c, "stage", str(nxt))
                        self.send_json(200, {"closed_stage": st, "handoff_digest": dig, "next_stage": nxt, "next_session_token": TOKENS[nxt]}, req_body=body); return
                    if p.path == "/api/finalize":
                        if st != 4 or self.headers.get("X-Session-Token") != TOKENS[4] or self.headers.get("X-Prior-Digest") != DIGESTS[3]:
                            self.send_json(401, {"error": "stage4_token_and_s3_digest_required"}, req_body=body); return
                        store.set_kv(c, "finalized", "1")
                        store.set_kv(c, "final_payload", json.dumps(body))
                        self.send_json(200, {"status": "FINALIZED", "seal": SEAL}, req_body=body); return
                self.send_json(404, {"error": "not_found"}, req_body=body)
    return H

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1"); ap.add_argument("--port", type=int, default=8829)
    ap.add_argument("--db", type=Path, required=True); ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args(); ThreadingHTTPServer((a.host, a.port), make_handler(Store(a.db, a.log_dir))).serve_forever()

if __name__ == "__main__": main()
