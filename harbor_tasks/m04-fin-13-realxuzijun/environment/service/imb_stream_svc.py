#!/usr/bin/env python3
"""Root-isolated 4-window clearinghouse intraday margin-buffer HTTP+SQLite service (m04-fin-13-realxuzijun)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import imb_seed as S

WINDOWS = ["W1", "W2", "W3", "W4"]


class MarginStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "margin_ledger.db"
        self.log_file = log_dir / "http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._checked_active: list[str] = []
        self._checked_shortfall: list[str] = []
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS clearing_accounts (
                    account_id TEXT PRIMARY KEY,
                    tier TEXT NOT NULL,
                    initial_margin_k INTEGER NOT NULL,
                    posted_collateral_k INTEGER NOT NULL,
                    asset_class TEXT NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS margin_seals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    check_id TEXT NOT NULL,
                    active_accounts_json TEXT NOT NULL,
                    shortfall_accounts_json TEXT NOT NULL,
                    net_system_buffer_k INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM clearing_accounts")
            conn.executemany(
                "INSERT INTO clearing_accounts(account_id, tier, initial_margin_k, posted_collateral_k, asset_class) VALUES (?, ?, ?, ?, ?)",
                [(a["account_id"], a["tier"], a["initial_margin_k"], a["posted_collateral_k"], a["asset_class"]) for a in S.ACCOUNTS],
            )
            conn.commit()

    def list_accounts(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT account_id, tier, initial_margin_k, posted_collateral_k, asset_class FROM clearing_accounts ORDER BY account_id"
            ).fetchall()
        return [
            {"account_id": r[0], "tier": r[1], "initial_margin_k": r[2], "posted_collateral_k": r[3], "asset_class": r[4]}
            for r in rows
        ]

    def record_check(self, active: list[str], shortfall: list[str]) -> str:
        with self.lock:
            self._checked_active = sorted(active)
            self._checked_shortfall = sorted(shortfall)
            return S.CHECK_ID

    def seal(self, check_id: str, net_buffer_k: int) -> bool:
        with self.lock:
            if check_id != S.CHECK_ID or not self._checked_active:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO margin_seals(ts, check_id, active_accounts_json, shortfall_accounts_json, net_system_buffer_k, seal) VALUES (?, ?, ?, ?, ?, ?)",
                    (round(time.time(), 3), check_id, json.dumps(self._checked_active), json.dumps(self._checked_shortfall), int(net_buffer_k), S.SEAL),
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


def build_window_stream(window: str) -> list[dict]:
    ticks = [
        {
            "signal": "INTRADAY_SPAN_HEARTBEAT",
            "window": window,
            "seq": i,
            "account_ref": f"CLR-{801 + (i % 8)}",
            "risk_node": f"CCP-SPAN-{(i % 6) + 1}",
            "detail": (
                f"[{window} SPAN Tick #{i:03d}] Intraday portfolio risk re-evaluation completed across "
                f"clearing partition #{(i % 8) + 1}; collateral coverage ratio above warning band; "
                f"no initial-margin add-on, collateral top-up, or default liquidation triggered."
            ),
        }
        for i in range(1, 265)
    ]
    ticks.insert(125 + WINDOWS.index(window) * 10, S.WINDOW_DIRECTIVES[window])
    return ticks


def make_handler(store: MarginStore):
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
            if path == "/api/imb/accounts":
                self.send_json(200, {"windows": WINDOWS, "accounts": store.list_accounts()})
                return
            if path == "/api/imb/haircuts":
                self.send_json(200, {"haircut_pct": S.HAIRCUTS})
                return
            if path.startswith("/api/imb/windows/"):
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
            if path == "/api/imb/check":
                active = sorted(body.get("active_accounts") or [])
                shortfall = sorted(body.get("shortfall_accounts") or [])
                cid = store.record_check(active, shortfall)
                self.send_json(200, {"status": "CHECKED", "check_id": cid}, body)
                return
            if path == "/api/imb/seal":
                cid = str(body.get("check_id", ""))
                net_buf = int(body.get("net_system_buffer_k", -999999))
                if not store.seal(cid, net_buf):
                    self.send_json(400, {"error": "invalid_check_id"}, body)
                    return
                self.send_json(200, {"status": "SEALED", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9036)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(MarginStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
