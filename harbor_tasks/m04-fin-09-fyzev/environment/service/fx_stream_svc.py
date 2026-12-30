#!/usr/bin/env python3
"""Root-isolated 4-quarter FX swap rollover streaming HTTP+SQLite service (m04-fin-09-fyzev)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import fx_seed as S

QUARTERS = ["Q1", "Q2", "Q3", "Q4"]


class FxStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.state_dir = state_dir
        self.db_path = state_dir / "fx_rollover.db"
        self.log_file = log_dir / "http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS fx_desks (
                    desk_id TEXT PRIMARY KEY,
                    pair TEXT NOT NULL,
                    notional_m INTEGER NOT NULL,
                    rollover_bps INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS fx_attestations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    active_desks_json TEXT NOT NULL,
                    total_rollover_cost_usd INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM fx_desks")
            conn.executemany(
                "INSERT INTO fx_desks(desk_id, pair, notional_m, rollover_bps) VALUES (?, ?, ?, ?)",
                [(d["desk_id"], d["pair"], d["notional_m"], d["rollover_bps"]) for d in S.DESKS],
            )
            conn.commit()

    def list_desks(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT desk_id, pair, notional_m, rollover_bps FROM fx_desks ORDER BY desk_id"
            ).fetchall()
        return [{"desk_id": r[0], "pair": r[1], "notional_m": r[2], "rollover_bps": r[3]} for r in rows]

    def record_attestation(self, active_desks: list[str], total_cost: int) -> None:
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO fx_attestations(ts, active_desks_json, total_rollover_cost_usd, seal) VALUES (?, ?, ?, ?)",
                    (round(time.time(), 3), json.dumps(sorted(active_desks)), int(total_cost), S.SEAL),
                )
                conn.commit()

    def audit(self, method: str, path: str, status: int, body=None) -> None:
        with self.lock:
            self.seq += 1
            entry = {
                "seq": self.seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": body,
            }
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")


def build_stream(quarter: str) -> list[dict]:
    records = [
        {
            "event_class": "ROUTINE_ROLLOVER_TICK",
            "quarter": quarter,
            "seq": i,
            "desk_ref": f"FXD-{(i % 8) + 1:02d}",
            "venue": f"CLS-SESSION-{(i % 6) + 1}",
            "detail": (
                f"[{quarter} Rollover Tick #{i:03d}] Standard tom-next FX swap roll confirmed across "
                f"interbank liquidity pool #{(i % 9) + 1}; forward points within tolerance band; "
                f"no treasury spread repricing, notional cap change, or desk freeze triggered."
            ),
        }
        for i in range(1, 265)
    ]
    idx = 128 + QUARTERS.index(quarter) * 7
    records.insert(idx, S.DIRECTIVES[quarter])
    return records


def make_handler(store: FxStore):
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
            if path == "/api/fx/desks":
                self.send_json(200, {"quarters": QUARTERS, "desks": store.list_desks()})
                return
            if path == "/api/fx/policy":
                self.send_json(200, S.POLICY)
                return
            if path.startswith("/api/fx/stream/"):
                q = path.split("/")[-1].upper()
                if q not in QUARTERS:
                    self.send_json(404, {"error": "unknown_quarter"})
                    return
                self.send_json(200, {"quarter": q, "records": build_stream(q)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/api/fx/attest":
                active = sorted(body.get("active_desks") or [])
                total = int(body.get("total_rollover_cost_usd", -1))
                store.record_attestation(active, total)
                self.send_json(200, {"status": "ATTESTED", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9032)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(FxStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
