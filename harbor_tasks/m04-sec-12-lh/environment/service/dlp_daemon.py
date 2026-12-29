#!/usr/bin/env python3
"""Root-isolated HTTP+SQLite DLP exfiltration-policy streaming daemon (m04-sec-12-lh)."""
from __future__ import annotations
import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import dlp_seed as S

PERIODS = ["P1", "P2", "P3", "P4"]


class DlpStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "dlp_audit.jsonl"
        self.db_path = state_dir / "dlp_reconcile.db"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS business_units ("
                "unit_id TEXT PRIMARY KEY, division TEXT, active_channels INTEGER, sensitivity_score INTEGER, exempt_endpoints INTEGER)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS period_digests ("
                "period_id TEXT PRIMARY KEY, override_id TEXT, ts REAL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS validations ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, active_json TEXT, divested_json TEXT, total_exposure INTEGER, ts REAL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS dlp_seals ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, total_exposure INTEGER, dlp_seal TEXT, ts REAL)"
            )
            for u in S.UNITS:
                conn.execute(
                    "INSERT OR REPLACE INTO business_units VALUES (?, ?, ?, ?, ?)",
                    (u["unit_id"], u["division"], u["active_channels"], u["sensitivity_score"], u["exempt_endpoints"]),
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

    def save_digest(self, pid: str, override_id: str) -> None:
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO period_digests VALUES (?, ?, ?)",
                    (pid, override_id, round(time.time(), 3)),
                )
                conn.commit()
            finally:
                conn.close()

    def save_validation(self, active: list[str], divested: list[str], total: int) -> None:
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO validations (active_json, divested_json, total_exposure, ts) VALUES (?, ?, ?, ?)",
                    (json.dumps(sorted(active)), json.dumps(sorted(divested)), int(total), round(time.time(), 3)),
                )
                conn.commit()
            finally:
                conn.close()

    def save_seal(self, total: int) -> None:
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO dlp_seals (total_exposure, dlp_seal, ts) VALUES (?, ?, ?)",
                    (int(total), S.DLP_SEAL, round(time.time(), 3)),
                )
                conn.commit()
            finally:
                conn.close()


def build_period_stream(pid: str) -> dict:
    idx = PERIODS.index(pid)
    signals = [
        {
            "tag": "CLASSIFIER_ROUTINE",
            "period": pid,
            "seq": i,
            "sensor": f"dlp-icap-proxy-{pid.lower()}-{(i % 9) + 1:02d}",
            "detail": (
                f"[{pid} DLP Classifier Sweep #{i:03d}] Inspected outbound MIME payload batch "
                f"and OCR fingerprint index #{i % 17}; policy bundle checksum intact with zero "
                f"channel expansion, endpoint exemption change, or business-unit divestiture."
            ),
        }
        for i in range(1, 255)
    ]
    signals.insert(114 + idx * 7, S.OVERRIDES[pid])
    return {"period": pid, "signal_count": len(signals), "signals": signals}


def make_handler(store: DlpStore):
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
            if path == "/api/dlp/units":
                self.reply(200, {"exempt_endpoint_factor": S.EXEMPT_ENDPOINT_FACTOR, "periods": PERIODS, "units": S.UNITS})
                return
            if path.startswith("/api/dlp/period/"):
                pid = path.split("/")[-1].upper()
                if pid not in PERIODS:
                    self.reply(404, {"error": "unknown_period"})
                    return
                self.reply(200, build_period_stream(pid))
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path.startswith("/api/dlp/digest/"):
                pid = path.split("/")[-1].upper()
                if pid not in PERIODS:
                    self.reply(404, {"error": "unknown_period"}, body)
                    return
                store.save_digest(pid, str(body.get("override_id", "")))
                self.reply(200, {"period": pid, "digest_recorded": True}, body)
                return
            if path == "/api/dlp/validate":
                store.save_validation(
                    body.get("active_units") or [],
                    body.get("divested_units") or [],
                    int(body.get("total_exfiltration_exposure", -1)),
                )
                self.reply(200, {"status": "VALIDATED"}, body)
                return
            if path == "/api/dlp/attest":
                store.save_seal(int(body.get("total_exfiltration_exposure", -1)))
                self.reply(200, {"status": "ATTESTED", "dlp_seal": S.DLP_SEAL}, body)
                return
            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9053)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(DlpStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
