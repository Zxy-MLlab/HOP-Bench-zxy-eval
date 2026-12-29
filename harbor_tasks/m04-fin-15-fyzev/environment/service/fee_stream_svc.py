#!/usr/bin/env python3
"""Root-isolated 4-quarter syndicate fee-split HTTP+SQLite service (m04-fin-15-fyzev)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import fee_seed as S

QUARTERS = ["Q1", "Q2", "Q3", "Q4"]


class FeeStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "syndicate_fees.db"
        self.log_file = log_dir / "fee_http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS syndicate_tranches (
                    tranche_id TEXT PRIMARY KEY,
                    borrower TEXT NOT NULL,
                    commitment_m INTEGER NOT NULL,
                    arrangement_bps INTEGER NOT NULL,
                    lead_share_pct INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS fee_settlements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    active_tranches_json TEXT NOT NULL,
                    total_lead_fee_usd INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM syndicate_tranches")
            conn.executemany(
                "INSERT INTO syndicate_tranches(tranche_id, borrower, commitment_m, arrangement_bps, lead_share_pct) VALUES (?, ?, ?, ?, ?)",
                [(t["tranche_id"], t["borrower"], t["commitment_m"], t["arrangement_bps"], t["lead_share_pct"]) for t in S.TRANCHES],
            )
            conn.commit()

    def list_tranches(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT tranche_id, borrower, commitment_m, arrangement_bps, lead_share_pct FROM syndicate_tranches ORDER BY tranche_id"
            ).fetchall()
        return [
            {"tranche_id": r[0], "borrower": r[1], "commitment_m": r[2], "arrangement_bps": r[3], "lead_share_pct": r[4]}
            for r in rows
        ]

    def record_settlement(self, active_tranches: list[str], total_lead_fee: int) -> None:
        with self.lock:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO fee_settlements(ts, active_tranches_json, total_lead_fee_usd, seal) VALUES (?, ?, ?, ?)",
                    (round(time.time(), 3), json.dumps(sorted(active_tranches)), int(total_lead_fee), S.SEAL),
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


def build_quarter_stream(quarter: str) -> list[dict]:
    records = [
        {
            "event_class": "SYNDICATE_CLEARING_TICK",
            "quarter": quarter,
            "seq": i,
            "tranche_ref": f"SYN-{(i % 8) + 1:02d}",
            "agent_desk": f"SYND-DESK-{(i % 5) + 1}",
            "detail": (
                f"[{quarter} Clearing Notice #{i:03d}] Routine syndicate lender allocation check "
                f"reconciled with administrative agent ledger #{(i % 7) + 1}; pro-rata participation "
                f"balances unchanged; no market-flex step-up, accordion upsize, withdrawal, or clawback."
            ),
        }
        for i in range(1, 265)
    ]
    records.insert(115 + QUARTERS.index(quarter) * 11, S.DIRECTIVES[quarter])
    return records


def make_handler(store: FeeStore):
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
            if path == "/api/syndicate/tranches":
                self.send_json(200, {"quarters": QUARTERS, "tranches": store.list_tranches()})
                return
            if path == "/api/syndicate/fee-schedule":
                self.send_json(200, S.FEE_SCHEDULE)
                return
            if path == "/api/syndicate/clawback-rules":
                self.send_json(200, S.CLAWBACK_RULES)
                return
            if path.startswith("/api/syndicate/stream/"):
                q = path.split("/")[-1].upper()
                if q not in QUARTERS:
                    self.send_json(404, {"error": "unknown_quarter"})
                    return
                self.send_json(200, {"quarter": q, "records": build_quarter_stream(q)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/api/syndicate/settle":
                active = sorted(body.get("active_tranches") or [])
                total = int(body.get("total_lead_fee_usd", -1))
                store.record_settlement(active, total)
                self.send_json(200, {"status": "SETTLED", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9037)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(FeeStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
