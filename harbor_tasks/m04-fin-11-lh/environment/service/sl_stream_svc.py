#!/usr/bin/env python3
"""Root-isolated 4-cycle stock-loan rebate streaming HTTP+SQLite service (m04-fin-11-lh)."""
from __future__ import annotations

import argparse
import contextlib
import enum
import json
import re
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

import sl_seed as seed_mod


class SettlementPhase(enum.Enum):
    IDLE = "idle"
    STAGED = "staged"
    FINALIZED = "finalized"


@contextlib.contextmanager
def open_ledger_db(db_file: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(db_file)
    try:
        yield conn
    finally:
        conn.close()


def bootstrap_ledger_schema(db_file: Path) -> None:
    ddl_statements = (
        """CREATE TABLE IF NOT EXISTS sl_pools (
            pool_id TEXT PRIMARY KEY,
            sector TEXT NOT NULL,
            collateral_m INTEGER NOT NULL,
            rebate_bps INTEGER NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS sl_settlements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            stage_token TEXT NOT NULL,
            active_pools_json TEXT NOT NULL,
            total_rebate_usd INTEGER NOT NULL,
            seal TEXT NOT NULL
        )""",
    )
    with open_ledger_db(db_file) as conn:
        for ddl in ddl_statements:
            conn.execute(ddl)
        conn.execute("DELETE FROM sl_pools")
        conn.executemany(
            "INSERT INTO sl_pools(pool_id, sector, collateral_m, rebate_bps) VALUES (?, ?, ?, ?)",
            list(seed_mod.iter_pool_specs()),
        )
        conn.commit()


def generate_cycle_frames(cycle_id: str, total_ticks: int = 264) -> Iterator[dict[str, Any]]:
    directive = seed_mod.CYCLE_DIRECTIVES[cycle_id]
    inject_at = 120 + seed_mod.CYCLE_SEQUENCE.index(cycle_id) * 8
    emitted = 0
    for tick_idx in range(1, total_ticks + 1):
        if emitted == inject_at:
            yield directive
        emitted += 1
        yield {
            "marker": "MARK_TO_MARKET_TICK",
            "cycle": cycle_id,
            "seq": tick_idx,
            "pool_ref": f"SLP-{11 + (tick_idx % 8)}",
            "custodian": f"DTCC-LOC-{(tick_idx % 6) + 1}",
            "detail": (
                f"[{cycle_id} Mark-to-Market #{tick_idx:03d}] Intraday equity lending collateral valuation matched "
                f"tri-party custodian feed #{(tick_idx % 8) + 1}; borrow utilization unchanged; "
                "no special rerate, collateral recall, pool suspension, or rebate bump applied."
            ),
        }


class RebateLedgerEngine:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_file = state_dir / "stock_loan.db"
        self._audit_path = log_dir / "http_audit.jsonl"
        self._mutex = threading.RLock()
        self._audit_seq = 0
        self._phase = SettlementPhase.IDLE
        self._staged: tuple[str, ...] = ()
        bootstrap_ledger_schema(self._db_file)

    def fetch_pools(self) -> list[dict[str, Any]]:
        with open_ledger_db(self._db_file) as conn:
            cur = conn.execute(
                "SELECT pool_id, sector, collateral_m, rebate_bps FROM sl_pools ORDER BY pool_id"
            )
            keys = ("pool_id", "sector", "collateral_m", "rebate_bps")
            return [dict(zip(keys, row)) for row in cur.fetchall()]

    def transition_stage(self, active_pools: list[str]) -> str:
        with self._mutex:
            self._staged = tuple(sorted(active_pools))
            self._phase = SettlementPhase.STAGED
            return seed_mod.STAGE_TOKEN

    def transition_finalize(self, stage_token: str, total_rebate_usd: int) -> bool:
        with self._mutex:
            if self._phase == SettlementPhase.IDLE or not self._staged:
                return False
            if stage_token != seed_mod.STAGE_TOKEN:
                return False
            stamp = round(time.time(), 3)
            with open_ledger_db(self._db_file) as conn:
                conn.execute(
                    "INSERT INTO sl_settlements(ts, stage_token, active_pools_json, total_rebate_usd, seal) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (stamp, stage_token, json.dumps(list(self._staged)), int(total_rebate_usd), seed_mod.SEAL),
                )
                conn.commit()
            self._phase = SettlementPhase.FINALIZED
            return True

    def record_audit(self, method: str, endpoint: str, status: int, body: Any = None) -> None:
        with self._mutex:
            self._audit_seq += 1
            line = json.dumps(
                {
                    "seq": self._audit_seq,
                    "ts": round(time.time(), 3),
                    "method": method,
                    "path": endpoint,
                    "status": status,
                    "req": body,
                }
            )
            with self._audit_path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")


RouteFn = Callable[[RebateLedgerEngine, re.Match[str], dict[str, Any] | None], tuple[int, dict[str, Any], bool]]


def _op_health(_eng: RebateLedgerEngine, _m: re.Match[str], _b: dict[str, Any] | None):
    return 200, {"ok": True}, False


def _op_pools(eng: RebateLedgerEngine, _m: re.Match[str], _b: dict[str, Any] | None):
    return 200, {"cycles": list(seed_mod.CYCLE_SEQUENCE), "pools": eng.fetch_pools()}, True


def _op_cycle(_eng: RebateLedgerEngine, m: re.Match[str], _b: dict[str, Any] | None):
    cid = m.group("cid").upper()
    if cid not in seed_mod.CYCLE_DIRECTIVES:
        return 404, {"error": "unknown_cycle"}, True
    return 200, {"cycle": cid, "records": list(generate_cycle_frames(cid))}, True


def _op_stage(eng: RebateLedgerEngine, _m: re.Match[str], body: dict[str, Any] | None):
    payload = body or {}
    token = eng.transition_stage(list(payload.get("active_pools") or []))
    return 200, {"status": "STAGED", "stage_token": token}, True


def _op_finalize(eng: RebateLedgerEngine, _m: re.Match[str], body: dict[str, Any] | None):
    payload = body or {}
    token = str(payload.get("stage_token", ""))
    total = int(payload.get("total_rebate_usd", -1))
    ok = eng.transition_finalize(token, total)
    if not ok:
        return 400, {"error": "invalid_stage_token"}, True
    return 200, {"status": "FINALIZED", "seal": seed_mod.SEAL}, True


ROUTE_TABLE: tuple[tuple[str, re.Pattern[str], RouteFn], ...] = (
    ("GET", re.compile(r"^/health$"), _op_health),
    ("GET", re.compile(r"^/api/sl/pools$"), _op_pools),
    ("GET", re.compile(r"^/api/sl/cycles/(?P<cid>[^/]+)$"), _op_cycle),
    ("POST", re.compile(r"^/api/sl/stage$"), _op_stage),
    ("POST", re.compile(r"^/api/sl/finalize$"), _op_finalize),
)


class LoanHttpServer(ThreadingHTTPServer):
    def __init__(self, bind_addr: tuple[str, int], engine: RebateLedgerEngine) -> None:
        super().__init__(bind_addr, LoanRequestHandler)
        self.engine = engine


class LoanRequestHandler(BaseHTTPRequestHandler):
    server: LoanHttpServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _decode_request_body(self) -> dict[str, Any] | None:
        if self.command != "POST":
            return None
        size = int(self.headers.get("Content-Length", "0"))
        if size <= 0:
            return {}
        return json.loads(self.rfile.read(size).decode("utf-8"))

    def _serve(self) -> None:
        endpoint = urlparse(self.path).path
        body = self._decode_request_body()
        status, payload, should_audit = 404, {"error": "not_found"}, True
        for method, pattern, handler_fn in ROUTE_TABLE:
            if method != self.command:
                continue
            matched = pattern.match(endpoint)
            if matched is not None:
                status, payload, should_audit = handler_fn(self.server.engine, matched, body)
                break
        if should_audit:
            self.server.engine.record_audit(self.command, endpoint, status, body)
        blob = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def do_GET(self) -> None:
        self._serve()

    def do_POST(self) -> None:
        self._serve()


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Stock-loan rebate streaming service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9034)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    return parser


def main() -> None:
    opts = build_cli_parser().parse_args()
    engine = RebateLedgerEngine(opts.state_dir, opts.log_dir)
    srv = LoanHttpServer((opts.host, opts.port), engine)
    srv.serve_forever()


if __name__ == "__main__":
    main()
