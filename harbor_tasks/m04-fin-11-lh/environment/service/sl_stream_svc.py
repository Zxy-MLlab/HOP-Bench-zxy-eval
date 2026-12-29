#!/usr/bin/env python3
"""Root-isolated 4-cycle stock-loan rebate streaming HTTP+SQLite service (m04-fin-11-lh)."""
from __future__ import annotations
import argparse, json, sqlite3, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import sl_seed as S

CYCLES = ["C1", "C2", "C3", "C4"]


class StockLoanStore:
    def __init__(self, state_dir: Path, log_dir: Path):
        self.db_path = state_dir / "stock_loan.db"
        self.log_file = log_dir / "http_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS sl_pools (
                    pool_id TEXT PRIMARY KEY,
                    sector TEXT NOT NULL,
                    collateral_m INTEGER NOT NULL,
                    rebate_bps INTEGER NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS sl_settlements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    stage_token TEXT NOT NULL,
                    active_pools_json TEXT NOT NULL,
                    total_rebate_usd INTEGER NOT NULL,
                    seal TEXT NOT NULL
                )"""
            )
            conn.execute("DELETE FROM sl_pools")
            conn.executemany(
                "INSERT INTO sl_pools(pool_id, sector, collateral_m, rebate_bps) VALUES (?, ?, ?, ?)",
                [(p["pool_id"], p["sector"], p["collateral_m"], p["rebate_bps"]) for p in S.POOLS],
            )
            conn.commit()
        self._staged_pools: list[str] = []

    def list_pools(self) -> list[dict]:
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT pool_id, sector, collateral_m, rebate_bps FROM sl_pools ORDER BY pool_id"
            ).fetchall()
        return [{"pool_id": r[0], "sector": r[1], "collateral_m": r[2], "rebate_bps": r[3]} for r in rows]

    def stage(self, active_pools: list[str]) -> str:
        with self.lock:
            self._staged_pools = sorted(active_pools)
            return S.STAGE_TOKEN

    def finalize(self, stage_token: str, total_rebate_usd: int) -> bool:
        with self.lock:
            if stage_token != S.STAGE_TOKEN or not self._staged_pools:
                return False
            with sqlite3.connect(self.db_path) as conn:
                conn.execute(
                    "INSERT INTO sl_settlements(ts, stage_token, active_pools_json, total_rebate_usd, seal) VALUES (?, ?, ?, ?, ?)",
                    (round(time.time(), 3), stage_token, json.dumps(self._staged_pools), int(total_rebate_usd), S.SEAL),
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


def build_cycle_stream(cycle: str) -> list[dict]:
    events = [
        {
            "marker": "MARK_TO_MARKET_TICK",
            "cycle": cycle,
            "seq": i,
            "pool_ref": f"SLP-{11 + (i % 8)}",
            "custodian": f"DTCC-LOC-{(i % 6) + 1}",
            "detail": (
                f"[{cycle} Mark-to-Market #{i:03d}] Intraday equity lending collateral valuation matched "
                f"tri-party custodian feed #{(i % 8) + 1}; borrow utilization unchanged; "
                f"no special rerate, collateral recall, pool suspension, or rebate bump applied."
            ),
        }
        for i in range(1, 265)
    ]
    events.insert(120 + CYCLES.index(cycle) * 8, S.CYCLE_DIRECTIVES[cycle])
    return events


def make_handler(store: StockLoanStore):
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
            if path == "/api/sl/pools":
                self.send_json(200, {"cycles": CYCLES, "pools": store.list_pools()})
                return
            if path.startswith("/api/sl/cycles/"):
                c = path.split("/")[-1].upper()
                if c not in CYCLES:
                    self.send_json(404, {"error": "unknown_cycle"})
                    return
                self.send_json(200, {"cycle": c, "records": build_cycle_stream(c)})
                return
            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path == "/api/sl/stage":
                active = sorted(body.get("active_pools") or [])
                tok = store.stage(active)
                self.send_json(200, {"status": "STAGED", "stage_token": tok}, body)
                return
            if path == "/api/sl/finalize":
                tok = str(body.get("stage_token", ""))
                tot = int(body.get("total_rebate_usd", -1))
                if not store.finalize(tok, tot):
                    self.send_json(400, {"error": "invalid_stage_token"}, body)
                    return
                self.send_json(200, {"status": "FINALIZED", "seal": S.SEAL}, body)
                return
            self.send_json(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9034)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(StockLoanStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
