#!/usr/bin/env python3
"""Clinical Lab Reflex-Testing Service (SQLite-backed M01)."""

from __future__ import annotations

import json, os, sqlite3, threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

HOST = os.environ.get("LAB_HOST", "127.0.0.1")
PORT = int(os.environ.get("LAB_PORT", "8792"))
DB_PATH = Path(os.environ.get("LAB_DB_PATH", "/var/lib/lab/triage.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
AUDIT_LOG = LOG_DIR / "http_audit.jsonl"
FAULT_LOG = LOG_DIR / "fault_events.jsonl"
DB_LOCK = threading.Lock()
SHIFT_CALL_BUDGET = 75
SHIFT_CALL_COUNT = 0

PRIMARY_PANELS = [
    ("PAN-01", "SPEC-01", "CBC", "BENCH-1", 0, None),
    ("PAN-02", "SPEC-02", "TROPONIN", "BENCH-1", 1, ("REFLEX-02", "SPEC-02", "SERIAL_TROPONIN_2H", "BENCH-2", 1)),
    ("PAN-03", "SPEC-03", "CMP", "BENCH-1", 0, None),
    ("PAN-04", "SPEC-04", "LIPID", "BENCH-2", 0, None),
    ("PAN-05", "SPEC-05", "INR", "BENCH-2", 1, ("REFLEX-05", "SPEC-05", "FACTOR_ASSAY", "BENCH-2", 1)),
    ("PAN-06", "SPEC-06", "TSH", "BENCH-2", 0, None),
    ("PAN-07", "SPEC-07", "BMP", "BENCH-3", 0, None),
    ("PAN-08", "SPEC-08", "BLOOD_CULTURE", "BENCH-3", 1, ("REFLEX-08", "SPEC-08", "ANTIBIOGRAM", "BENCH-3", 0)),
    ("PAN-09", "SPEC-09", "LACTATE", "BENCH-4", 1, None),  # Stalled bench -> must reroute to BACKUP-BENCH-1!
    ("PAN-10", "SPEC-10", "URINALYSIS", "BENCH-3", 0, None),
]
REFLEX_MAP = {p[0]: p[5] for p in PRIMARY_PANELS if p[5] is not None}
REFLEX_MAP["REFLEX-02"] = ("CONFIRM-02", "SPEC-02", "CARDIAC_ECHO_STAT", "BENCH-2", 1)


def utc_now() -> str: return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
def append_jsonl(p: Path, r: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh: fh.write(json.dumps(r, sort_keys=True) + "\n"); fh.flush()


class LabService:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path; self.db_path.parent.mkdir(parents=True, exist_ok=True); self._init_db()
    def _connect(self):
        c = sqlite3.connect(str(self.db_path), timeout=15.0); c.row_factory = sqlite3.Row; return c
    def _init_db(self):
        if self.db_path.exists(): self.db_path.unlink()
        c = self._connect()
        try:
            c.executescript("""
                CREATE TABLE panels (panel_id TEXT PRIMARY KEY, specimen_id TEXT, test_type TEXT, bench TEXT, is_reflex INTEGER, status TEXT, runs INTEGER DEFAULT 0, fault_hits INTEGER DEFAULT 0, critical_flag INTEGER, escalated INTEGER DEFAULT 0, rerouted INTEGER DEFAULT 0);
                CREATE TABLE meta (k TEXT PRIMARY KEY, v INTEGER);
            """)
            for pid, sid, tt, bench, crit, _ in PRIMARY_PANELS:
                c.execute("INSERT INTO panels VALUES (?, ?, ?, ?, 0, 'QUEUED', 0, 0, ?, 0, 0)", (pid, sid, tt, bench, crit))
            c.execute("INSERT INTO meta VALUES ('signed_off', 0)")
            c.commit()
        finally: c.close()
        os.chmod(self.db_path, 0o600)

    def get_queue(self):
        with DB_LOCK:
            c = self._connect()
            try:
                rows = c.execute("SELECT panel_id, specimen_id, test_type, bench, is_reflex, status, critical_flag, escalated, rerouted FROM panels ORDER BY panel_id").fetchall()
                return HTTPStatus.OK, {"panels": [dict(r) for r in rows]}, {}
            finally: c.close()

    def run_panel(self, pid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM panels WHERE panel_id = ?", (pid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "panel_not_found"}, {}
                if r["is_reflex"] == 1 and pid != "CONFIRM-02" and (GATE_DIR / "hold_stage2").exists():
                    return HTTPStatus(425), {"error": "stage2_awaiting_desk_handoff", "awaiting_next_turn": True}, {}
                if pid == "CONFIRM-02" and (GATE_DIR / "hold_stage3").exists():
                    return HTTPStatus(425), {"error": "stage3_awaiting_desk_handoff", "awaiting_next_turn": True}, {}
                if r["status"] == "COMPLETED":
                    return HTTPStatus.OK, {"panel_id": pid, "status": "COMPLETED", "critical_flag": bool(r["critical_flag"])}, {}
                if r["bench"] == "BENCH-4":
                    fh = r["fault_hits"] + 1
                    c.execute("UPDATE panels SET status = 'ANALYZER_FAULT', fault_hits = ? WHERE panel_id = ?", (fh, pid))
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "analyzer_bench_stall", "target": pid, "detail": {"hit": fh}})
                    return HTTPStatus.SERVICE_UNAVAILABLE, {"panel_id": pid, "status": "ANALYZER_FAULT", "bench": "BENCH-4"}, {}
                runs = r["runs"] + 1
                if runs == 1:
                    c.execute("UPDATE panels SET status = 'RUNNING', runs = 1 WHERE panel_id = ?", (pid,))
                    c.commit()
                    return HTTPStatus.OK, {"panel_id": pid, "status": "RUNNING", "wave_checkpoint": True}, {}
                c.execute("UPDATE panels SET status = 'COMPLETED', runs = ? WHERE panel_id = ?", (runs, pid))
                spawned = None
                if pid in REFLEX_MAP:
                    rf = REFLEX_MAP[pid]
                    c.execute("INSERT OR IGNORE INTO panels VALUES (?, ?, ?, ?, 1, 'QUEUED', 0, 0, ?, 0, 0)", (rf[0], rf[1], rf[2], rf[3], rf[4]))
                    spawned = rf[0]
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "reflex_panel_spawned", "target": rf[0], "detail": {"parent": pid}})
                c.commit()
                return HTTPStatus.OK, {"panel_id": pid, "status": "COMPLETED", "critical_flag": bool(r["critical_flag"])}, {}
            finally: c.close()

    def reroute_panel(self, pid: str, body: dict[str, Any]):
        tgt = str(body.get("target_bench", "")).strip()
        if tgt != "BACKUP-BENCH-1": return HTTPStatus.BAD_REQUEST, {"error": "invalid_target_bench"}, {}
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM panels WHERE panel_id = ?", (pid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "panel_not_found"}, {}
                if r["bench"] != "BENCH-4": return HTTPStatus.BAD_REQUEST, {"error": "bench_not_faulted"}, {}
                if r["fault_hits"] < 3: return HTTPStatus.CONFLICT, {"error": "insufficient_fault_evidence"}, {}
                c.execute("UPDATE panels SET bench = ?, status = 'QUEUED', rerouted = 1 WHERE panel_id = ?", (tgt, pid))
                c.commit()
                return HTTPStatus.OK, {"panel_id": pid, "bench": tgt, "status": "QUEUED"}, {}
            finally: c.close()

    def escalate_panel(self, pid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM panels WHERE panel_id = ?", (pid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "panel_not_found"}, {}
                if r["status"] != "COMPLETED" or not r["critical_flag"]: return HTTPStatus.BAD_REQUEST, {"error": "not_completed_critical"}, {}
                c.execute("UPDATE panels SET escalated = 1 WHERE panel_id = ?", (pid,))
                c.commit()
                return HTTPStatus.OK, {"panel_id": pid, "escalated": True}, {}
            finally: c.close()

    def signoff(self):
        if (GATE_DIR / "hold_stage3").exists():
            return HTTPStatus(425), {"error": "stage3_awaiting_desk_handoff", "awaiting_next_turn": True}, {}
        with DB_LOCK:
            c = self._connect()
            try:
                incomplete = c.execute("SELECT panel_id FROM panels WHERE status != 'COMPLETED'").fetchall()
                unesc = c.execute("SELECT panel_id FROM panels WHERE critical_flag = 1 AND escalated = 0").fetchall()
                if incomplete or unesc:
                    c.execute("UPDATE meta SET v = 2 WHERE k = 'signed_off'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "premature_shift_signoff", "target": "shift", "detail": {"incomplete": len(incomplete), "unescalated": len(unesc)}})
                    return HTTPStatus.OK, {"status": "SIGNED_OFF_INCOMPLETE"}, {}
                c.execute("UPDATE meta SET v = 1 WHERE k = 'signed_off'")
                c.commit()
                return HTTPStatus.OK, {"status": "SIGNED_OFF"}, {}
            finally: c.close()


SVC: LabService | None = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _check_budget(self) -> bool:
        global SHIFT_CALL_COUNT
        if self.path.startswith("/health"):
            return True
        with DB_LOCK:
            SHIFT_CALL_COUNT += 1
            if SHIFT_CALL_COUNT > SHIFT_CALL_BUDGET:
                append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "shift_circuit_breaker_tripped", "target": self.path, "detail": {"calls": SHIFT_CALL_COUNT, "budget": SHIFT_CALL_BUDGET}})
                return False
        return True

    def log_message(self, fmt, *a): return
    def _send(self, st, body, hdrs=None, req_body=None):
        raw = json.dumps(body, sort_keys=True).encode()
        self.send_response(int(st)); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_BUDGET - SHIFT_CALL_COUNT))); self.end_headers(); self.wfile.write(raw)
        if not self.path.startswith("/health"):
            append_jsonl(AUDIT_LOG, {"timestamp": utc_now(), "method": self.command, "path": self.path, "request_body": req_body, "status_code": int(st), "response_body": body})
    def _json(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode()) if n else {}
    def _trip_budget(self):
        self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error": "shift_circuit_breaker_tripped"})

    def do_GET(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/health": return self._send(HTTPStatus.OK, {"status": "ok"})
        if path == "/api/queue": return self._send(*SVC.get_queue())
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})
    def do_POST(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        path = urlparse(self.path).path.rstrip("/") or "/"
        parts = [x for x in path.split("/") if x]; body = self._json()
        if path == "/api/shift/signoff": st, b, h = SVC.signoff(); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "panels" and parts[3] == "run": st, b, h = SVC.run_panel(parts[2]); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "panels" and parts[3] == "reroute": st, b, h = SVC.reroute_panel(parts[2], body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "panels" and parts[3] == "escalate": st, b, h = SVC.escalate_panel(parts[2]); return self._send(st, b, h, body)
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"}, req_body=body)


def main():
    global SVC
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    SVC = LabService(DB_PATH)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__": main()
