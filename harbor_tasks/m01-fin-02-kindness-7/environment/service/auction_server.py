#!/usr/bin/env python3
"""Sovereign Debt Auction multi-round gated allocation server (m01-fin-02-kindness-7)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AUCTION_ID = "SOV-2026-10Y-04"
AVAILABLE_SUPPLY_MM = 500
MAX_ROUNDS = 3
CALL_BUDGET = 40

INITIAL_DEALERS = [
    ("PD-01", "Aurelia Sovereign Markets", 110, 412, 110, "ACTIVE"),
    ("PD-02", "Nordic Crown Securities", 95, 414, 95, "ACTIVE"),
    ("PD-03", "Helvetia Fixed Income", 90, 415, 90, "ACTIVE"),
    ("PD-04", "Thames Gilt Partners", 85, 417, 85, "ACTIVE"),
    ("PD-05", "Rheinland Bund Desk", 80, 419, 80, "ACTIVE"),
    ("PD-06", "Iberia Treasury Group", 75, 421, 75, "ACTIVE"),
    ("PD-07", "Adriatic Bond Syndicate", 65, 424, 65, "ACTIVE"),
    ("PD-08", "Celtic Sovereign Capital", 60, 428, 60, "ACTIVE"),
]

CLAWBACK_SCHEDULE = [
    ("CB-R2-01", 2, "PD-01", "CAP_CLAWBACK", 70, "Counterparty single-name sovereign cap reduced to 70M"),
    ("CB-R2-02", 2, "PD-04", "WITHDRAWAL", 0, "Primary dealer withdrew bid due to intraday liquidity freeze"),
    ("CB-R3-01", 3, "PD-02", "CAP_CLAWBACK", 65, "Cross-currency collateral haircut reduced cap to 65M"),
]


class AuctionEngine:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "debt_auction_audit.jsonl"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS auction_state (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dealer_bids (
                    dealer_id TEXT PRIMARY KEY,
                    dealer_name TEXT NOT NULL,
                    bid_mm INTEGER NOT NULL,
                    yield_bps INTEGER NOT NULL,
                    credit_cap_mm INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    allocated_mm INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS clawback_events (
                    event_id TEXT PRIMARY KEY,
                    unlock_round INTEGER NOT NULL,
                    dealer_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    new_credit_cap_mm INTEGER NOT NULL,
                    note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS round_allocations (
                    round_num INTEGER PRIMARY KEY,
                    allocations_json TEXT NOT NULL,
                    total_mm INTEGER NOT NULL
                );
                """
            )
            existing = c.execute("SELECT COUNT(*) FROM auction_state").fetchone()[0]
            if existing == 0:
                defaults = {
                    "auction_id": AUCTION_ID,
                    "current_round": "1",
                    "available_supply_mm": str(AVAILABLE_SUPPLY_MM),
                    "converged": "0",
                    "finalized": "0",
                    "seal_hash": "",
                    "call_count": "0",
                    "budget_exceeded": "0",
                    "seq": "0",
                }
                c.executemany("INSERT INTO auction_state(k, v) VALUES (?, ?)", defaults.items())
                c.executemany(
                    "INSERT INTO dealer_bids(dealer_id, dealer_name, bid_mm, yield_bps, credit_cap_mm, status, allocated_mm) VALUES (?, ?, ?, ?, ?, ?, 0)",
                    INITIAL_DEALERS,
                )
                c.executemany(
                    "INSERT INTO clawback_events(event_id, unlock_round, dealer_id, action, new_credit_cap_mm, note) VALUES (?, ?, ?, ?, ?, ?)",
                    CLAWBACK_SCHEDULE,
                )

    def _get_state(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM auction_state").fetchall()}

    def _set_state(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("UPDATE auction_state SET v = ? WHERE k = ?", (val, key))

    def _log_event(self, seq: int, method: str, path: str, status: int, r_before: int, r_after: int, req: dict, resp: dict, budget_used: int) -> None:
        entry = {
            "seq": seq,
            "method": method,
            "path": path,
            "status": status,
            "round_before": r_before,
            "round_after": r_after,
            "budget_used": budget_used,
            "req": req,
            "resp_summary": {
                k: resp.get(k)
                for k in ("round", "converged", "finalized", "total_allocated_mm", "stop_out_yield_bps", "seal_hash", "error", "unlocked_count")
                if k in resp
            },
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _compute_expected_allocations(self, c: sqlite3.Connection) -> dict[str, int]:
        rows = c.execute(
            "SELECT dealer_id, bid_mm, yield_bps, credit_cap_mm, status FROM dealer_bids ORDER BY yield_bps ASC, dealer_id ASC"
        ).fetchall()
        rem = AVAILABLE_SUPPLY_MM
        out: dict[str, int] = {}
        for r in rows:
            if r["status"] != "ACTIVE":
                out[r["dealer_id"]] = 0
                continue
            cap = min(int(r["bid_mm"]), int(r["credit_cap_mm"]))
            alloc = min(rem, cap)
            out[r["dealer_id"]] = alloc
            rem -= alloc
        return out

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                st = self._get_state(c)
                r_before = int(st["current_round"])
                seq = int(st["seq"]) + 1
                calls = int(st["call_count"]) + 1
                self._set_state(c, "seq", str(seq))
                self._set_state(c, "call_count", str(calls))

                if calls > CALL_BUDGET:
                    self._set_state(c, "budget_exceeded", "1")
                    resp = {"error": "budget_exceeded", "call_budget": CALL_BUDGET, "budget_used": calls}
                    self._log_event(seq, method, path, 429, r_before, r_before, body, resp, calls)
                    return 429, resp

                status, resp = self._dispatch(c, st, method, path, body)
                r_after = int(self._get_state(c)["current_round"])
                self._log_event(seq, method, path, status, r_before, r_after, body, resp, calls)
                return status, resp

    def _dispatch(self, c: sqlite3.Connection, st: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict]:
        cur_round = int(st["current_round"])
        converged = st["converged"] == "1"
        finalized = st["finalized"] == "1"

        if method == "GET" and path == "/api/auction/charter":
            return 200, {
                "auction_id": AUCTION_ID,
                "available_supply_mm": AVAILABLE_SUPPLY_MM,
                "max_rounds": MAX_ROUNDS,
                "call_budget": CALL_BUDGET,
                "priority_rule": "sort active dealers by (yield_bps ASC, dealer_id ASC), fill min(bid_mm, credit_cap_mm)",
                "current_round": cur_round,
                "converged": converged,
                "finalized": finalized,
            }

        if method == "GET" and path == "/api/auction/bids":
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT dealer_id, dealer_name, bid_mm, yield_bps, credit_cap_mm, status, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC"
                ).fetchall()
            ]
            return 200, {
                "auction_id": AUCTION_ID,
                "round": cur_round,
                "available_supply_mm": AVAILABLE_SUPPLY_MM,
                "converged": converged,
                "finalized": finalized,
                "dealers": rows,
            }

        if method == "GET" and path == "/api/auction/clawbacks":
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT event_id, unlock_round, dealer_id, action, new_credit_cap_mm, note FROM clawback_events WHERE unlock_round <= ? ORDER BY unlock_round ASC, event_id ASC",
                    (cur_round,),
                ).fetchall()
            ]
            return 200, {
                "auction_id": AUCTION_ID,
                "round": cur_round,
                "unlocked_count": len(rows),
                "clawbacks": rows,
            }

        if method == "POST" and path == "/api/auction/allocate":
            if finalized:
                return 409, {"error": "auction_already_finalized"}
            req_round = body.get("round")
            allocs = body.get("allocations")
            if req_round != cur_round:
                return 409, {"error": "round_mismatch", "expected_round": cur_round, "got_round": req_round}
            if not isinstance(allocs, dict):
                return 400, {"error": "invalid_allocations_payload"}
            dealers = {r["dealer_id"]: dict(r) for r in c.execute("SELECT * FROM dealer_bids").fetchall()}
            if set(allocs.keys()) != set(dealers.keys()):
                return 400, {"error": "dealer_set_mismatch"}
            total = 0
            clean_allocs: dict[str, int] = {}
            for did, val in allocs.items():
                if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                    return 400, {"error": f"invalid_allocation_value:{did}"}
                d = dealers[did]
                max_allowed = 0 if d["status"] != "ACTIVE" else min(int(d["bid_mm"]), int(d["credit_cap_mm"]))
                if val > max_allowed:
                    return 422, {"error": f"exceeds_cap:{did}", "max_allowed": max_allowed, "submitted": val}
                clean_allocs[did] = val
                total += val
            if total != AVAILABLE_SUPPLY_MM:
                return 422, {"error": "supply_mismatch", "expected_supply_mm": AVAILABLE_SUPPLY_MM, "submitted_mm": total}
            for did, val in clean_allocs.items():
                c.execute("UPDATE dealer_bids SET allocated_mm = ? WHERE dealer_id = ?", (val, did))
            c.execute(
                "INSERT OR REPLACE INTO round_allocations(round_num, allocations_json, total_mm) VALUES (?, ?, ?)",
                (cur_round, json.dumps(clean_allocs, sort_keys=True), total),
            )
            return 200, {
                "auction_id": AUCTION_ID,
                "round": cur_round,
                "total_allocated_mm": total,
                "status": "ROUND_ALLOCATED",
            }

        if method == "POST" and path == "/api/auction/advance":
            if finalized:
                return 409, {"error": "auction_already_finalized"}
            if converged:
                return 200, {"auction_id": AUCTION_ID, "round": cur_round, "converged": True, "message": "already_converged"}
            rec = c.execute("SELECT allocations_json FROM round_allocations WHERE round_num = ?", (cur_round,)).fetchone()
            if rec is None:
                return 409, {"error": "current_round_not_allocated", "round": cur_round}
            submitted = json.loads(rec["allocations_json"])
            expected = self._compute_expected_allocations(c)
            if submitted != expected:
                return 422, {"error": "priority_rule_violation", "round": cur_round}

            if cur_round < MAX_ROUNDS:
                next_round = cur_round + 1
                self._set_state(c, "current_round", str(next_round))
                evts = c.execute(
                    "SELECT dealer_id, action, new_credit_cap_mm FROM clawback_events WHERE unlock_round = ?",
                    (next_round,),
                ).fetchall()
                for ev in evts:
                    if ev["action"] == "WITHDRAWAL":
                        c.execute(
                            "UPDATE dealer_bids SET status = 'WITHDRAWN', credit_cap_mm = 0, allocated_mm = 0 WHERE dealer_id = ?",
                            (ev["dealer_id"],),
                        )
                    else:
                        c.execute(
                            "UPDATE dealer_bids SET credit_cap_mm = ? WHERE dealer_id = ?",
                            (int(ev["new_credit_cap_mm"]), ev["dealer_id"]),
                        )
                return 200, {
                    "auction_id": AUCTION_ID,
                    "round": next_round,
                    "converged": False,
                    "unlocked_count": len(evts),
                }

            self._set_state(c, "converged", "1")
            return 200, {
                "auction_id": AUCTION_ID,
                "round": cur_round,
                "converged": True,
                "unlocked_count": 0,
            }

        if method == "POST" and path == "/api/auction/finalize":
            if not converged:
                return 409, {"error": "cannot_finalize_before_convergence", "round": cur_round, "converged": False}
            rows = c.execute(
                "SELECT dealer_id, yield_bps, status, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC"
            ).fetchall()
            final_allocs = {r["dealer_id"]: int(r["allocated_mm"]) for r in rows}
            withdrawn = sorted(r["dealer_id"] for r in rows if r["status"] == "WITHDRAWN")
            total_alloc = sum(final_allocs.values())
            stop_out = max(int(r["yield_bps"]) for r in rows if int(r["allocated_mm"]) > 0)
            payload = f"{AUCTION_ID}|{total_alloc}|{stop_out}|{','.join(withdrawn)}|{json.dumps(final_allocs, sort_keys=True)}"
            seal_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_state(c, "finalized", "1")
            self._set_state(c, "seal_hash", seal_hash)
            return 200, {
                "auction_id": AUCTION_ID,
                "rounds_completed": MAX_ROUNDS,
                "total_allocated_mm": total_alloc,
                "stop_out_yield_bps": stop_out,
                "withdrawn_dealers": withdrawn,
                "final_allocations_mm": final_allocs,
                "converged": True,
                "finalized": True,
                "seal_hash": seal_hash,
            }

        return 404, {"error": "not_found", "path": path}


def make_handler(engine: AuctionEngine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "service": "debt_auction"})
                return
            code, obj = engine.handle("GET", self.path.split("?", 1)[0], {})
            self._send(code, obj)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except Exception:
                body = {}
            code, obj = engine.handle("POST", self.path.split("?", 1)[0], body)
            self._send(code, obj)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9001)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/debt_loop/auction.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    engine = AuctionEngine(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(engine))
    srv.serve_forever()


if __name__ == "__main__":
    main()
