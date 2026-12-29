#!/usr/bin/env python3
"""Root-isolated Sovereign Wealth Fund fee-rebate streaming daemon (m04-fin-12-lh)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import swf_seed as S

PERIODS = ["P1", "P2", "P3", "P4"]


class SwfStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "swf_audit.db"
        self.log_file = log_dir / "swf_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._verified_eligible: list[str] = []
        self._verified_gross: int = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS swf_certifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    ticket TEXT NOT NULL,
                    eligible_json TEXT NOT NULL,
                    gross_rebate_usd INTEGER NOT NULL,
                    net_rebate_usd INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.commit()

    def verify_hurdles(self, eligible: list[str], gross_usd: int) -> str:
        with self.lock:
            self._verified_eligible = sorted(eligible)
            self._verified_gross = int(gross_usd)
            return S.TICKET

    def certify(self, ticket: str, net_usd: int) -> bool:
        with self.lock:
            if ticket != S.TICKET or not self._verified_eligible:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO swf_certifications(ts, ticket, eligible_json, gross_rebate_usd, net_rebate_usd, seal) VALUES (?, ?, ?, ?, ?, ?)",
                    (round(time.time(), 3), ticket, json.dumps(self._verified_eligible), self._verified_gross, int(net_usd), S.SEAL),
                )
                conn.commit()
            return True

    def audit(self, method: str, path: str, status: int, body=None) -> None:
        with self.lock:
            self.seq += 1
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "seq": self.seq, "ts": round(time.time(), 3),
                    "method": method, "path": path, "status": status, "req": body,
                }) + "\n")


def build_period_stream(period: str) -> list[dict]:
    logs = [
        {
            "classification": "ROUTINE_OVERSIGHT_LOG",
            "period": period,
            "seq": i,
            "manager_ref": f"MGR-{(i % 8) + 1:02d}",
            "custody_unit": f"SWF-TRUST-{(i % 5) + 1}",
            "detail": (
                f"[{period} Mandate Review #{i:03d}] Periodic external-manager fee schedule and "
                f"side-letter attestation verified against master custody feed #{(i % 7) + 1}; "
                f"no MFN step-up, AUM redemption, mandate termination, or clawback triggered."
            ),
        }
        for i in range(1, 265)
    ]
    logs.insert(118 + PERIODS.index(period) * 11, S.PERIOD_DIRECTIVES[period])
    return logs


def make_handler(store: SwfStore):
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
            if path == "/cli/managers":
                self.send_json(200, {"periods": PERIODS, "managers": S.MANAGERS})
                return
            if path.startswith("/cli/period/"):
                p = path.split("/")[-1].upper()
                if p not in PERIODS:
                    self.send_json(404, {"error": "unknown_period"})
                    return
                self.send_json(200, {"period": p, "records": build_period_stream(p)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/cli/verify-hurdles":
                elig = sorted(body.get("eligible") or [])
                gross = int(body.get("gross_rebate_usd", -1))
                tkt = store.verify_hurdles(elig, gross)
                self.send_json(200, {"status": "VERIFIED", "ticket": tkt}, body)
                return
            if path == "/cli/certify":
                tkt = str(body.get("ticket", ""))
                net = int(body.get("net_rebate_usd", -1))
                if not store.certify(tkt, net):
                    self.send_json(400, {"error": "invalid_ticket"}, body)
                    return
                self.send_json(200, {"status": "CERTIFIED", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9035)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(SwfStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
