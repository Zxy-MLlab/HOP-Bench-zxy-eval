#!/usr/bin/env python3
"""Root-isolated HTTP+SQLite API-Gateway rate-anomaly streaming daemon (m04-sec-15-fyzev)."""
from __future__ import annotations
import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import apigw_seed as S

QUARTERS = ["Q1", "Q2", "Q3", "Q4"]


class ApigwStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "apigw_audit.jsonl"
        self.db_path = state_dir / "apigw_ledger.db"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gateways ("
                "gateway_id TEXT PRIMARY KEY, pop_region TEXT, burst_incidents INTEGER, severity_weight INTEGER, bypass_tokens INTEGER)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS quarter_checkpoints ("
                "quarter_id TEXT PRIMARY KEY, directive_id TEXT, ts REAL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS reconciliations ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, active_json TEXT, retired_json TEXT, total_score INTEGER, ts REAL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ledger_seals ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, total_score INTEGER, ledger_seal TEXT, ts REAL)"
            )
            for g in S.GATEWAYS:
                conn.execute(
                    "INSERT OR REPLACE INTO gateways VALUES (?, ?, ?, ?, ?)",
                    (g["gateway_id"], g["pop_region"], g["burst_incidents"], g["severity_weight"], g["bypass_tokens"]),
                )
            conn.commit()
        finally:
            conn.close()

    def audit(self, method: str, path: str, status: int, body: dict | None = None) -> None:
        with self.lock:
            self.seq += 1
            rec = {"seq": self.seq, "ts": round(time.time(), 3), "method": method, "path": path, "status": status, "req": body}
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")

    def save_checkpoint(self, qid: str, directive_id: str) -> None:
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO quarter_checkpoints VALUES (?, ?, ?)",
                    (qid, directive_id, round(time.time(), 3)),
                )
                conn.commit()
            finally:
                conn.close()

    def save_reconcile(self, active: list[str], retired: list[str], total: int) -> None:
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO reconciliations (active_json, retired_json, total_score, ts) VALUES (?, ?, ?, ?)",
                    (json.dumps(sorted(active)), json.dumps(sorted(retired)), int(total), round(time.time(), 3)),
                )
                conn.commit()
            finally:
                conn.close()

    def save_seal(self, total: int) -> None:
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO ledger_seals (total_score, ledger_seal, ts) VALUES (?, ?, ?)",
                    (int(total), S.LEDGER_SEAL, round(time.time(), 3)),
                )
                conn.commit()
            finally:
                conn.close()


def build_quarter_stream(qid: str) -> dict:
    idx = QUARTERS.index(qid)
    records = [
        {
            "tag": "RATE_LIMIT_HEARTBEAT",
            "quarter": qid,
            "seq": i,
            "node": f"kong-edge-{qid.lower()}-{(i % 8) + 1:02d}",
            "detail": (
                f"[{qid} Edge Rate-Limit Telemetry #{i:03d}] Sampled sliding-window Redis quota "
                f"bucket #{i % 23} and upstream latency percentile; steady traffic envelope with "
                f"no burst-threshold breach, bypass-token grant, or gateway retirement recorded."
            ),
        }
        for i in range(1, 261)
    ]
    records.insert(110 + idx * 9, S.DIRECTIVES[qid])
    return {"quarter": qid, "record_count": len(records), "records": records}


def make_handler(store: ApigwStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def reply(self, code: int, obj: dict, req_body: dict | None = None) -> None:
            path = urlparse(self.path).path
            if path != "/health":
                store.audit(self.command, path, code, req_body)
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.reply(200, {"ok": True})
                return
            if path == "/api/apigw/gateways":
                self.reply(200, {"gateways": S.GATEWAYS})
                return
            if path == "/api/apigw/thresholds":
                self.reply(200, {"bypass_penalty": S.BYPASS_PENALTY, "quarters": QUARTERS})
                return
            if path.startswith("/api/apigw/quarter/"):
                qid = path.split("/")[-1].upper()
                if qid not in QUARTERS:
                    self.reply(404, {"error": "unknown_quarter"})
                    return
                self.reply(200, build_quarter_stream(qid))
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path.startswith("/api/apigw/checkpoint/"):
                qid = path.split("/")[-1].upper()
                if qid not in QUARTERS:
                    self.reply(404, {"error": "unknown_quarter"}, body)
                    return
                store.save_checkpoint(qid, str(body.get("directive_id", "")))
                self.reply(200, {"quarter": qid, "checkpointed": True}, body)
                return
            if path == "/api/apigw/reconcile":
                store.save_reconcile(
                    body.get("active_gateways") or [],
                    body.get("retired_gateways") or [],
                    int(body.get("total_anomaly_score", -1)),
                )
                self.reply(200, {"status": "RECONCILED"}, body)
                return
            if path == "/api/apigw/finalize":
                store.save_seal(int(body.get("total_anomaly_score", -1)))
                self.reply(200, {"status": "FINALIZED", "ledger_seal": S.LEDGER_SEAL}, body)
                return
            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9055)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(ApigwStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
