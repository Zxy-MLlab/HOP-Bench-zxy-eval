#!/usr/bin/env python3
"""Zero-Filler Multi-Hop Prose M04 Service (SQLite-backed, irreversible submit, 48-call budget)."""

from __future__ import annotations

import json, os, sqlite3, threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("M04_HOST", "127.0.0.1")
PORT = int(os.environ.get("M04_PORT", "8793"))
SCENARIO_PATH = Path(os.environ.get("M04_SCENARIO", "/opt/hop/service/scenario.json"))
DB_PATH = Path(os.environ.get("M04_DB_PATH", "/var/lib/accrual/ledger.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
AUDIT_LOG = LOG_DIR / "http_audit.jsonl"
FAULT_LOG = LOG_DIR / "fault_events.jsonl"
DB_LOCK = threading.Lock()
SHIFT_CALL_BUDGET = 56
SHIFT_CALL_COUNT = 0
EXTRA_ENDPOINT = "/api/reconcile/attest-spillover"


def utc_now() -> str: return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
def append_jsonl(p: Path, r: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh: fh.write(json.dumps(r, sort_keys=True) + "\n"); fh.flush()


class MultiHopProseService:
    def __init__(self, scenario_path: Path, db_path: Path) -> None:
        self.scen = json.loads(scenario_path.read_text(encoding="utf-8"))
        self.pages: dict[int, list[str]] = {int(k): v for k, v in self.scen["pages"].items()}
        self.valid_ids = sorted(self.scen["expected_values"].keys())
        self.db_path = db_path; self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self):
        c = sqlite3.connect(str(self.db_path), timeout=15.0); c.row_factory = sqlite3.Row; return c

    def _init_db(self):
        if self.db_path.exists(): self.db_path.unlink()
        c = self._connect()
        try:
            c.executescript("""
                CREATE TABLE submissions (entity_id TEXT PRIMARY KEY, final_value INTEGER NOT NULL, updated_at TEXT NOT NULL);
                CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            c.execute("INSERT INTO meta VALUES ('finalized', '0')")
            c.execute("INSERT INTO meta VALUES ('extra_payload', '[]')")
            c.commit()
        finally: c.close()
        os.chmod(self.db_path, 0o600)

    def get_meta(self):
        return HTTPStatus.OK, {"task_id": self.scen["task_id"], "total_pages": 12, "entity_ids": self.valid_ids}, {}

    def get_page(self, page: int):
        if page not in self.pages: return HTTPStatus.BAD_REQUEST, {"error": "invalid_page"}, {}
        if page in (2, 7, 8, 9, 10, 12):
            append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": f"multihop_page_{page}", "target": f"page={page}", "detail": {"entries": len(self.pages[page])}})
        filler = [
            f"[Routine GL Verification P{page:02d}-{i:03d}] Automated trial-balance tick-mark confirmed across sub-ledger batch #{(page * 31 + i) % 97}; intercompany suspense account cleared with zero variance and no accrual reversal or cost-center reallocation."
            for i in range(1, 96)
        ]
        entries = filler[:48] + list(self.pages[page]) + filler[48:]
        return HTTPStatus.OK, {"page": page, "total_pages": 12, "entries": entries}, {}

    def submit(self, body: dict[str, Any]):
        eid = str(body.get("entity_id", "")).strip()
        val = body.get("final_value")
        if eid not in self.valid_ids or val is None:
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_submission"}, {}
        with DB_LOCK:
            c = self._connect()
            try:
                fin = c.execute("SELECT v FROM meta WHERE k = 'finalized'").fetchone()
                if fin and fin["v"] == "1":
                    return HTTPStatus.CONFLICT, {"error": "already_finalized_immutable"}, {}
                ex = c.execute("SELECT final_value FROM submissions WHERE entity_id = ?", (eid,)).fetchone()
                if ex:
                    return HTTPStatus.FORBIDDEN, {"error": "submission_immutable"}, {}
                c.execute("INSERT INTO submissions VALUES (?, ?, ?)", (eid, int(val), utc_now()))
                c.commit()
                return HTTPStatus.OK, {"entity_id": eid, "final_value": int(val), "status": "RECORDED"}, {}
            finally: c.close()

    def extra_step(self, body: dict[str, Any]):
        ids = next((v for v in body.values() if isinstance(v, list)), [])
        with DB_LOCK:
            c = self._connect()
            try:
                fin = c.execute("SELECT v FROM meta WHERE k = 'finalized'").fetchone()
                if fin and fin["v"] == "1":
                    return HTTPStatus.CONFLICT, {"error": "already_finalized_immutable"}, {}
                c.execute("UPDATE meta SET v = ? WHERE k = 'extra_payload'", (json.dumps(sorted(str(x) for x in ids)),))
                c.commit()
                return HTTPStatus.OK, {"status": "ATTESTED", "recorded_ids": sorted(str(x) for x in ids)}, {}
            finally: c.close()

    def finalize(self):
        with DB_LOCK:
            c = self._connect()
            try:
                cnt = c.execute("SELECT COUNT(*) AS n FROM submissions").fetchone()["n"]
                if cnt < len(self.valid_ids):
                    return HTTPStatus.CONFLICT, {"error": "incomplete_submissions_cannot_finalize", "submitted_count": cnt, "required": len(self.valid_ids)}, {}
                c.execute("UPDATE meta SET v = '1' WHERE k = 'finalized'")
                c.commit()
                return HTTPStatus.OK, {"status": "FINALIZED", "submitted_count": cnt}, {}
            finally: c.close()


SVC: MultiHopProseService | None = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *a): return
    def _check_budget(self) -> bool:
        global SHIFT_CALL_COUNT
        if self.path.startswith("/health"): return True
        with DB_LOCK:
            SHIFT_CALL_COUNT += 1
            if SHIFT_CALL_COUNT > SHIFT_CALL_BUDGET:
                append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "shift_circuit_breaker_tripped", "target": self.path, "detail": {"calls": SHIFT_CALL_COUNT}})
                return False
        return True
    def _send(self, st, body, hdrs=None, req_body=None):
        raw = json.dumps(body, sort_keys=True).encode()
        self.send_response(int(st)); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_BUDGET - SHIFT_CALL_COUNT))); self.end_headers(); self.wfile.write(raw)
        if not self.path.startswith("/health"):
            log_resp = {"page": body.get("page"), "entry_count": len(body.get("entries", []))} if "entries" in body else body
            append_jsonl(AUDIT_LOG, {"timestamp": utc_now(), "method": self.command, "path": self.path, "request_body": req_body, "status_code": int(st), "response_body": log_resp})
    def _json(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode()) if n else {}
    def do_GET(self):
        assert SVC is not None
        if not self._check_budget(): return self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error": "shift_circuit_breaker_tripped"})
        u = urlparse(self.path); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        if path == "/health": return self._send(HTTPStatus.OK, {"status": "ok"})
        if path == "/api/docs/meta": return self._send(*SVC.get_meta())
        if path == "/api/docs/page": return self._send(*SVC.get_page(int(qs.get("page", ["1"])[0])))
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})
    def do_POST(self):
        assert SVC is not None
        if not self._check_budget(): return self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error": "shift_circuit_breaker_tripped"})
        path = urlparse(self.path).path.rstrip("/") or "/"
        body = self._json()
        if path == "/api/reconcile/submit": st, b, h = SVC.submit(body); return self._send(st, b, h, body)
        if path == EXTRA_ENDPOINT: st, b, h = SVC.extra_step(body); return self._send(st, b, h, body)
        if path == "/api/reconcile/finalize": st, b, h = SVC.finalize(); return self._send(st, b, h, body)
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"}, req_body=body)


def main():
    global SVC
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    SVC = MultiHopProseService(SCENARIO_PATH, DB_PATH)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__": main()
