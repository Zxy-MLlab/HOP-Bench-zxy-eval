#!/usr/bin/env python3
"""Root-isolated commodity warehouse receipt storage daemon (m04-fin-16-kindness-7)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import whr_seed as S

MONTHS = ["M1", "M2", "M3", "M4"]


class WhrStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "whr_state.db"
        self.log_file = log_dir / "whr_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS whr_finalizations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    active_lots_json TEXT NOT NULL,
                    total_accrual_usd INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.commit()

    def save_finalization(self, active_lots: list[str], total_accrual_usd: int) -> None:
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO whr_finalizations(ts, active_lots_json, total_accrual_usd, seal) VALUES (?, ?, ?, ?)",
                    (round(time.time(), 3), json.dumps(sorted(active_lots)), int(total_accrual_usd), S.SEAL),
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


def build_month_stream(month: str) -> list[dict]:
    items = [
        {
            "record_type": "VAULT_TALLY_LOG",
            "month": month,
            "seq": i,
            "lot_ref": f"WHR-{101 + (i % 8)}",
            "depot": f"LME-SHED-{(i % 6) + 1}",
            "detail": (
                f"[{month} Vault Tally #{i:03d}] Routine forklift barcode inventory scan confirmed "
                f"bundle seal integrity in bonded compound #{(i % 8) + 1}; moisture readings nominal; "
                f"no partial loadout, grade downgrade, warrant cancellation, or storage extension."
            ),
        }
        for i in range(1, 265)
    ]
    items.insert(105 + MONTHS.index(month) * 13, S.MONTH_DIRECTIVES[month])
    return items


def make_handler(store: WhrStore):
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
            if path == "/cli/lots":
                self.send_json(200, {"months": MONTHS, "lots": S.LOTS})
                return
            if path == "/cli/tariffs":
                self.send_json(200, {"daily_cents_per_ton": S.TARIFFS})
                return
            if path == "/cli/grade-rules":
                self.send_json(200, S.GRADE_RULES)
                return
            if path.startswith("/cli/stream/"):
                m = path.split("/")[-1].upper()
                if m not in MONTHS:
                    self.send_json(404, {"error": "unknown_month"})
                    return
                self.send_json(200, {"month": m, "records": build_month_stream(m)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/cli/finalize":
                active = sorted(body.get("active_lots") or [])
                total = int(body.get("total_accrual_usd", -1))
                store.save_finalization(active, total)
                self.send_json(200, {"status": "FINALIZED", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9038)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(WhrStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
