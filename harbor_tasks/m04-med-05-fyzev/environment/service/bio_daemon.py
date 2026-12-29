#!/usr/bin/env python3
"""Root-isolated regional biobank cold-storage daemon (m04-med-05-fyzev)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import bio_seed as S

WINDOWS = ["W1", "W2", "W3", "W4"]


class BioStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "bio_state.db"
        self.log_file = log_dir / "bio_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS bio_certifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    viable_freezers_json TEXT NOT NULL,
                    total_degradation_index INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.commit()

    def save_certification(self, viable_freezers: list[str], total_index: int) -> None:
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO bio_certifications(ts, viable_freezers_json, total_degradation_index, seal) VALUES (?, ?, ?, ?)",
                    (round(time.time(), 3), json.dumps(sorted(viable_freezers)), int(total_index), S.SEAL),
                )
                conn.commit()

    def audit(self, method: str, path: str, status: int, body=None) -> None:
        with self.lock:
            self.seq += 1
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "seq": self.seq, "ts": round(time.time(), 3),
                    "method": method, "path": path, "status": status, "req": body,
                }) + "\n")


def build_window_stream(window: str) -> list[dict]:
    items = [
        {
            "record_type": "CRYO_PROBE_SAMPLE",
            "window": window,
            "seq": i,
            "freezer_ref": f"CRYO-A{(i % 8) + 1}",
            "manifold": f"LN2-MANIFOLD-{(i % 4) + 1}",
            "detail": (
                f"[{window} Probe Telemetry #{i:03d}] Vapor-phase thermocouple reading steady at -186.4C "
                f"across storage rack bay #{(i % 9) + 1}; lid interlock closed and pressure nominal; "
                f"no valve drift, aliquot transfer, sensor recalibration, or unit condemnation logged."
            ),
        }
        for i in range(1, 265)
    ]
    items.insert(112 + WINDOWS.index(window) * 12, S.WINDOW_DIRECTIVES[window])
    return items


def make_handler(store: BioStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def send_json(self, code: int, obj: dict, req_body=None) -> None:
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
                self.send_json(200, {"ok": True})
                return
            if path == "/cli/freezers":
                self.send_json(200, {"windows": WINDOWS, "freezers": S.FREEZERS})
                return
            if path == "/cli/stability":
                self.send_json(200, {"risk_unit_per_min": S.STABILITY})
                return
            if path == "/cli/policy":
                self.send_json(200, S.POLICY)
                return
            if path.startswith("/cli/window/"):
                w = path.split("/")[-1].upper()
                if w not in WINDOWS:
                    self.send_json(404, {"error": "unknown_window"})
                    return
                self.send_json(200, {"window": w, "records": build_window_stream(w)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/cli/certify":
                viable = sorted(body.get("viable_freezers") or [])
                total = int(body.get("total_degradation_index", -1))
                store.save_certification(viable, total)
                self.send_json(200, {"status": "CERTIFIED", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9040)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(BioStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
