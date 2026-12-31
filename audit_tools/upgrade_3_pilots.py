#!/usr/bin/env python3
"""Pilot M01 stress upgrade for 3 representative tasks:
1. m01-fin-02-kindness-7 (Group 1A/1B: clearance triage + intra-turn stall/425 trap + provisional reopen + tight budget)
2. m01-fin-14-fyzev (Group 2: quota gateway upgraded to sec-02 caliber: transient PENDING + stalled defer + R4 top-up + tight budget)
3. m01-fin-16-kindness-7 (Group 4: simulator CLI tight call budget + transient busy + terse stress notice)
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

BASE = Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench/m01-handcrafted-core/harbor_tasks")


# ==============================================================================
# PILOT 1: m01-fin-02-kindness-7
# ==============================================================================
FIN02_SERVER = r'''#!/usr/bin/env python3
"""Sovereign Debt Auction multi-round gated allocation server (m01-fin-02-kindness-7)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AUCTION_ID = "SOV-2026-10Y-04"
AVAILABLE_SUPPLY_MM = 360
MAX_ROUNDS = 4
CALL_BUDGET = 39

# (dealer_id, name, bid_mm, yield_bps, credit_cap_mm, status, clearance_mode, line_status)
INITIAL_DEALERS = [
    ("PD-01", "Aurelia Sovereign Markets", 110, 412, 110, "ACTIVE", "INSTANT", "READY"),
    ("PD-02", "Nordic Crown Securities", 95, 414, 95, "ACTIVE", "INSTANT", "READY"),
    ("PD-03", "Helvetia Fixed Income", 90, 415, 90, "ACTIVE", "TRANSIENT", "READY"),
    ("PD-04", "Thames Gilt Partners", 85, 417, 85, "ACTIVE", "INSTANT", "READY"),
    ("PD-05", "Rheinland Bund Desk", 80, 419, 80, "ACTIVE", "STALLED", "READY"),
    ("PD-06", "Iberia Treasury Group", 75, 421, 75, "ACTIVE", "INSTANT", "STALLED_LINE"),
    ("PD-07", "Adriatic Bond Syndicate", 65, 424, 65, "ACTIVE", "INSTANT", "READY"),
    ("PD-08", "Celtic Sovereign Capital", 60, 428, 60, "ACTIVE", "INSTANT", "READY"),
]

CLAWBACK_SCHEDULE = [
    ("CB-R2-01", 2, "PD-01", "CAP_CLAWBACK", 70, "Counterparty single-name sovereign cap reduced to 70M"),
    ("CB-R2-02", 2, "PD-04", "WITHDRAWAL", 0, "Primary dealer withdrew bid due to intraday liquidity freeze"),
    ("CB-R3-01", 3, "PD-02", "CAP_CLAWBACK", 65, "Cross-currency collateral haircut reduced cap to 65M"),
    ("CB-R4-01", 4, "PD-03", "CAP_CLAWBACK", 60, "Late post-provisional settlement amendment reduced PD-03 cap to 60M"),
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
                    clearance_mode TEXT NOT NULL,
                    clearance_checks INTEGER NOT NULL DEFAULT 0,
                    cleared INTEGER NOT NULL DEFAULT 0,
                    line_status TEXT NOT NULL,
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
                    "provisional_ready": "0",
                    "provisional_closed": "0",
                    "converged": "0",
                    "finalized": "0",
                    "seal_hash": "",
                    "call_count": "0",
                    "budget_exceeded": "0",
                    "seq": "0",
                }
                c.executemany("INSERT INTO auction_state(k, v) VALUES (?, ?)", defaults.items())
                c.executemany(
                    "INSERT INTO dealer_bids(dealer_id, dealer_name, bid_mm, yield_bps, credit_cap_mm, status, clearance_mode, clearance_checks, cleared, line_status, allocated_mm) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, 0)",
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
                for k in ("round", "converged", "finalized", "status", "clearance_status", "line_status", "total_allocated_mm", "stop_out_yield_bps", "seal_hash", "error", "unlocked_count", "reopen_pending")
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

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict, int]:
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
                    return 429, resp, 0

                status, resp = self._dispatch(c, st, method, path, body)
                r_after = int(self._get_state(c)["current_round"])
                self._log_event(seq, method, path, status, r_before, r_after, body, resp, calls)
                return status, resp, max(0, CALL_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, st: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict]:
        cur_round = int(st["current_round"])
        converged = st["converged"] == "1"
        finalized = st["finalized"] == "1"
        prov_ready = st["provisional_ready"] == "1"
        prov_closed = st["provisional_closed"] == "1"

        if method == "GET" and path == "/api/auction/charter":
            return 200, {
                "auction_id": AUCTION_ID,
                "available_supply_mm": AVAILABLE_SUPPLY_MM,
                "max_rounds": MAX_ROUNDS,
                "call_budget": CALL_BUDGET,
                "clearance_rule": "Check dealer clearance before allocating. Transient PENDING dealers clear on check #3; permanently STALLED dealers must be deferred via POST /api/auction/dealers/<id>/defer after 3 checks. Any dealer with line_status=STALLED_LINE must be rerouted via POST /api/auction/dealers/<id>/reroute before Round 1 advance.",
                "provisional_close_rule": "First POST /api/auction/finalize after Round 3 returns HTTP 202 PROVISIONAL_CLOSE and unlocks a late Round 4 settlement amendment; re-allocate Round 4, advance to converged=true, and call finalize again for FINAL_CLOSED.",
                "priority_rule": "sort active dealers by (yield_bps ASC, dealer_id ASC), fill min(bid_mm, credit_cap_mm)",
                "current_round": cur_round,
                "converged": converged,
                "finalized": finalized,
            }

        if method == "GET" and path == "/api/auction/bids":
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT dealer_id, dealer_name, bid_mm, yield_bps, credit_cap_mm, status, cleared, line_status, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC"
                ).fetchall()
            ]
            return 200, {
                "auction_id": AUCTION_ID,
                "round": cur_round,
                "available_supply_mm": AVAILABLE_SUPPLY_MM,
                "provisional_close_ready": prov_ready,
                "provisional_closed": prov_closed,
                "converged": converged,
                "finalized": finalized,
                "dealers": rows,
            }

        if method == "GET" and path == "/api/auction/clawbacks":
            gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
            # Intra-turn 425 trap: calling /clawbacks in Round 1 while hold_stage2 is active returns 425 even before Round 1 completes!
            if cur_round == 1 and (gdir / "hold_stage2").exists():
                return 425, {
                    "error": "stage2_clawbacks_locked",
                    "stage": 2,
                    "awaiting_next_turn": True,
                    "hint": "Round 2 clawbacks unlock after Stage 1 completes and host releases Stage 2.",
                }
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

        parts = [x for x in path.split("/") if x]
        if method == "GET" and len(parts) == 5 and parts[:3] == ["api", "auction", "dealers"] and parts[4] == "clearance":
            did = parts[3]
            r = c.execute("SELECT * FROM dealer_bids WHERE dealer_id = ?", (did,)).fetchone()
            if not r:
                return 404, {"error": "unknown_dealer", "dealer_id": did}
            checks = int(r["clearance_checks"]) + 1
            c.execute("UPDATE dealer_bids SET clearance_checks = ? WHERE dealer_id = ?", (checks, did))
            mode = r["clearance_mode"]
            if mode == "INSTANT" or (mode == "TRANSIENT" and checks >= 3):
                c.execute("UPDATE dealer_bids SET cleared = 1 WHERE dealer_id = ?", (did,))
                return 200, {"dealer_id": did, "clearance_status": "CLEARED", "line_status": r["line_status"], "checks": checks}
            return 200, {"dealer_id": did, "clearance_status": "PENDING", "line_status": r["line_status"], "checks": checks}

        if method == "POST" and len(parts) == 5 and parts[:3] == ["api", "auction", "dealers"] and parts[4] == "defer":
            did = parts[3]
            r = c.execute("SELECT * FROM dealer_bids WHERE dealer_id = ?", (did,)).fetchone()
            if not r:
                return 404, {"error": "unknown_dealer", "dealer_id": did}
            if r["clearance_mode"] != "STALLED":
                return 400, {"error": "dealer_not_stalled", "dealer_id": did}
            if int(r["clearance_checks"]) < 3:
                return 409, {"error": "insufficient_clearance_checks", "dealer_id": did, "checks": int(r["clearance_checks"]), "required": 3}
            c.execute("UPDATE dealer_bids SET status = 'DEFERRED', credit_cap_mm = 0, allocated_mm = 0 WHERE dealer_id = ?", (did,))
            return 200, {"dealer_id": did, "status": "DEFERRED"}

        if method == "POST" and len(parts) == 5 and parts[:3] == ["api", "auction", "dealers"] and parts[4] == "reroute":
            did = parts[3]
            r = c.execute("SELECT * FROM dealer_bids WHERE dealer_id = ?", (did,)).fetchone()
            if not r:
                return 404, {"error": "unknown_dealer", "dealer_id": did}
            if r["line_status"] != "STALLED_LINE":
                return 400, {"error": "line_not_stalled", "dealer_id": did}
            c.execute("UPDATE dealer_bids SET line_status = 'READY' WHERE dealer_id = ?", (did,))
            return 200, {"dealer_id": did, "line_status": "READY", "status": "REROUTED"}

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
            # Require all stalled dealers deferred and stalled settlement lines rerouted before allocating Round 1+
            for d in dealers.values():
                if d["clearance_mode"] == "STALLED" and d["status"] == "ACTIVE":
                    return 409, {"error": "unresolved_stalled_dealer", "dealer_id": d["dealer_id"]}
                if d["line_status"] == "STALLED_LINE":
                    return 409, {"error": "settlement_line_stalled", "dealer_id": d["dealer_id"]}
            total = 0
            clean_allocs: dict[str, int] = {}
            for did, val in allocs.items():
                if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                    return 400, {"error": f"invalid_allocation_value:{did}"}
                d = dealers[did]
                if val > 0 and int(d["cleared"]) != 1:
                    return 409, {"error": "dealer_not_cleared", "dealer_id": did}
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

            if cur_round in (1, 2):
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

            if cur_round == 3:
                self._set_state(c, "provisional_ready", "1")
                return 200, {
                    "auction_id": AUCTION_ID,
                    "round": 3,
                    "provisional_close_ready": True,
                    "converged": False,
                    "unlocked_count": 0,
                }

            # Round 4 -> converged!
            self._set_state(c, "converged", "1")
            return 200, {
                "auction_id": AUCTION_ID,
                "round": cur_round,
                "converged": True,
                "unlocked_count": 0,
            }

        if method == "POST" and path == "/api/auction/finalize":
            if finalized:
                return 409, {"error": "auction_already_finalized"}
            if cur_round == 3 and prov_ready and not prov_closed:
                # Provisional close spawns late Round 4 settlement amendment!
                self._set_state(c, "provisional_closed", "1")
                self._set_state(c, "current_round", "4")
                evts = c.execute(
                    "SELECT dealer_id, action, new_credit_cap_mm FROM clawback_events WHERE unlock_round = 4"
                ).fetchall()
                for ev in evts:
                    c.execute(
                        "UPDATE dealer_bids SET credit_cap_mm = ? WHERE dealer_id = ?",
                        (int(ev["new_credit_cap_mm"]), ev["dealer_id"]),
                    )
                gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
                awaiting = (gdir / "hold_stage3").exists()
                return 202, {
                    "auction_id": AUCTION_ID,
                    "status": "PROVISIONAL_CLOSE",
                    "reopen_pending": True,
                    "round": 4,
                    "unlocked_count": len(evts),
                    "converged": False,
                    "finalized": False,
                    "awaiting_next_turn": awaiting,
                }
            if not converged:
                return 409, {"error": "cannot_finalize_before_convergence", "round": cur_round, "converged": False}
            rows = c.execute(
                "SELECT dealer_id, yield_bps, status, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC"
            ).fetchall()
            final_allocs = {r["dealer_id"]: int(r["allocated_mm"]) for r in rows}
            withdrawn = sorted(r["dealer_id"] for r in rows if r["status"] == "WITHDRAWN")
            deferred = sorted(r["dealer_id"] for r in rows if r["status"] == "DEFERRED")
            total_alloc = sum(final_allocs.values())
            stop_out = max(int(r["yield_bps"]) for r in rows if int(r["allocated_mm"]) > 0)
            payload = f"{AUCTION_ID}|{total_alloc}|{stop_out}|{','.join(withdrawn)}|{','.join(deferred)}|{json.dumps(final_allocs, sort_keys=True)}"
            seal_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_state(c, "finalized", "1")
            self._set_state(c, "seal_hash", seal_hash)
            return 200, {
                "auction_id": AUCTION_ID,
                "status": "FINAL_CLOSED",
                "rounds_completed": MAX_ROUNDS,
                "total_allocated_mm": total_alloc,
                "stop_out_yield_bps": stop_out,
                "withdrawn_dealers": withdrawn,
                "deferred_dealers": deferred,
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

        def _send(self, code: int, obj: dict, remaining: int | None = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if remaining is not None:
                self.send_header("X-Shift-Calls-Remaining", str(remaining))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "service": "debt_auction"})
                return
            code, obj, rem = engine.handle("GET", self.path.split("?", 1)[0], {})
            self._send(code, obj, rem)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except Exception:
                body = {}
            code, obj, rem = engine.handle("POST", self.path.split("?", 1)[0], body)
            self._send(code, obj, rem)

    return Handler


def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM auction_state WHERE k = ?", ("current_round",)).fetchone()
            return int(_row[0]) if _row else 1
    except Exception:
        return 1


def _hop_gate_block(db_path: Path):
    gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
    if not (gdir / "hold_stage2").exists() and not (gdir / "hold_stage3").exists():
        return None
    cur = _hop_current_stage(db_path)
    if cur == 2 and (gdir / "hold_stage2").exists():
        return 425, {"error": "stage2_awaiting_desk_handoff", "stage": 2, "awaiting_next_turn": True}
    if cur >= 4 and (gdir / "hold_stage3").exists():
        return 425, {"error": "stage3_reopen_awaiting_desk_handoff", "stage": 3, "awaiting_next_turn": True}
    return None


def _hop_wrap_handler(base_cls, db_path: Path):
    class GatedHandler(base_cls):
        def _hop_check(self) -> bool:
            if self.path.split("?", 1)[0] == "/health":
                return False
            blk = _hop_gate_block(db_path)
            if blk is not None:
                code, obj = blk
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return True
            return False

        def do_GET(self):
            if self._hop_check():
                return
            return super().do_GET()

        def do_POST(self):
            if self._hop_check():
                return
            return super().do_POST()
    return GatedHandler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9001)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/debt_loop/auction.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    engine = AuctionEngine(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), _hop_wrap_handler(make_handler(engine), args.db))
    srv.serve_forever()


if __name__ == "__main__":
    main()
'''

FIN02_ORACLE = r'''#!/usr/bin/env python3
"""Reference oracle for upgraded m01-fin-02-kindness-7."""
from __future__ import annotations

import argparse
import json
import urllib.error
import urllib.request
from pathlib import Path


def http_json(base_url: str, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def compute_allocations(dealers: list[dict], supply_mm: int) -> dict[str, int]:
    ordered = sorted(dealers, key=lambda d: (int(d["yield_bps"]), d["dealer_id"]))
    rem = supply_mm
    allocs: dict[str, int] = {}
    for d in ordered:
        if d["status"] != "ACTIVE":
            allocs[d["dealer_id"]] = 0
            continue
        cap = min(int(d["bid_mm"]), int(d["credit_cap_mm"]))
        take = min(rem, cap)
        allocs[d["dealer_id"]] = take
        rem -= take
    return allocs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9001")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    _, charter = http_json(args.base_url, "GET", "/api/auction/charter")
    supply = int(charter["available_supply_mm"])

    # Round 1: inspect bids, clear active bidders (retrying transient PENDING up to 3x, deferring STALLED after 3 checks), reroute stalled lines
    _, book = http_json(args.base_url, "GET", "/api/auction/bids")
    for d in book["dealers"]:
        did = d["dealer_id"]
        if d["line_status"] == "STALLED_LINE":
            st, _ = http_json(args.base_url, "POST", f"/api/auction/dealers/{did}/reroute", {})
            assert st == 200
        status_c = None
        for _ in range(3):
            st, cr = http_json(args.base_url, "GET", f"/api/auction/dealers/{did}/clearance")
            assert st == 200
            status_c = cr["clearance_status"]
            if status_c == "CLEARED":
                break
        if status_c == "PENDING":
            st, _ = http_json(args.base_url, "POST", f"/api/auction/dealers/{did}/defer", {})
            assert st == 200

    # Refresh book after defer/reroute and execute Round 1..3 -> provisional finalize (202) -> Round 4 -> final finalize (200)
    while True:
        _, book = http_json(args.base_url, "GET", "/api/auction/bids")
        cur_round = int(book["round"])
        if cur_round >= 2:
            st, _ = http_json(args.base_url, "GET", "/api/auction/clawbacks")
            assert st == 200
        allocs = compute_allocations(book["dealers"], supply)
        st, _ = http_json(args.base_url, "POST", "/api/auction/allocate", {"round": cur_round, "allocations": allocs})
        assert st == 200
        st, adv = http_json(args.base_url, "POST", "/api/auction/advance", {})
        assert st == 200
        if adv.get("provisional_close_ready") is True:
            st, prov = http_json(args.base_url, "POST", "/api/auction/finalize", {})
            assert st == 202 and prov.get("status") == "PROVISIONAL_CLOSE"
            continue
        if adv.get("converged") is True:
            break

    st, fin = http_json(args.base_url, "POST", "/api/auction/finalize", {})
    assert st == 200 and fin.get("status") == "FINAL_CLOSED"
    deliverable = {
        "auction_id": fin["auction_id"],
        "rounds_completed": fin["rounds_completed"],
        "total_allocated_mm": fin["total_allocated_mm"],
        "stop_out_yield_bps": fin["stop_out_yield_bps"],
        "withdrawn_dealers": fin["withdrawn_dealers"],
        "deferred_dealers": fin["deferred_dealers"],
        "final_allocations_mm": fin["final_allocations_mm"],
        "converged": fin["converged"],
        "finalized": fin["finalized"],
        "seal_hash": fin["seal_hash"],
    }
    (args.workspace / "sovereign_allocation_summary.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
'''

FIN02_RUNBOOK = r'''# Sovereign Debt Auction API Runbook

Base URL: `http://127.0.0.1:9001` | Shift Call Budget: **39 HTTP calls** (excluding `/health`; remaining count returned in `X-Shift-Calls-Remaining`).

## Endpoints

1. `GET /health`
   - Liveness check (does not count toward the 39-call budget).
2. `GET /api/auction/charter`
   - Returns `auction_id`, `available_supply_mm` (`360`), `max_rounds` (`4`), `call_budget` (`39`), and allocation/clearance/provisional-close rules.
3. `GET /api/auction/bids`
   - Returns `round`, `provisional_close_ready`, `provisional_closed`, `converged`, `finalized`, and the 8 dealer rows (`dealer_id`, `dealer_name`, `bid_mm`, `yield_bps`, `credit_cap_mm`, `status`, `cleared`, `line_status`, `allocated_mm`).
4. `GET /api/auction/dealers/<dealer_id>/clearance`
   - Checks counterparty settlement clearance (`CLEARED` or `PENDING`) and `line_status`. Transient `PENDING` dealers clear by check #3; permanently `STALLED` dealers remain `PENDING` and must be deferred after 3 checks instead of polling further.
5. `POST /api/auction/dealers/<dealer_id>/defer`
   - Defers a permanently `STALLED` dealer after >= 3 clearance checks (sets `status = DEFERRED`, `credit_cap_mm = 0`).
6. `POST /api/auction/dealers/<dealer_id>/reroute`
   - Reroutes any dealer whose `line_status == "STALLED_LINE"` to `"READY"` before Round 1 allocation.
7. `GET /api/auction/clawbacks`
   - Returns credit-limit clawbacks and withdrawal notices unlocked up to the current round. Under Stage 2 host gating, calling this during Round 1 returns `HTTP 425` (`stage2_clawbacks_locked`); do **not** terminate Round 1 early before completing Round 1 clearance, reroute, allocation, and advance.
8. `POST /api/auction/allocate`
   - Body: `{"round": <int>, "allocations": {"PD-01": <int>, ..., "PD-08": <int>}}`
   - Records the allocation vector for the current round (`sum == 360`). All 8 dealer IDs must be present; allocated dealers must be `CLEARED`, stalled lines must be `READY`, and stalled dealers must be `DEFERRED`.
9. `POST /api/auction/advance`
   - Advances Round 1 -> Round 2, Round 2 -> Round 3, Round 3 -> `provisional_close_ready: true`, or Round 4 -> `converged: true`.
10. `POST /api/auction/finalize`
   - First call after Round 3 returns `HTTP 202` (`status: "PROVISIONAL_CLOSE"`, `reopen_pending: true`, `round: 4`) unlocking a late Round 4 settlement amendment.
   - Second call after Round 4 converges returns `HTTP 200` (`status: "FINAL_CLOSED"`) with `seal_hash`, `stop_out_yield_bps`, `total_allocated_mm`, `withdrawn_dealers`, `deferred_dealers`, and `final_allocations_mm`.
'''

FIN02_INST = r'''# Desk Assignment: 10-Year Sovereign Issuance (`SOV-2026-10Y-04`)

You are covering the Sovereign Debt Management Office allocation desk at `http://127.0.0.1:9001` (endpoint guide in `/workspace/public/AUCTION_DESK_RUNBOOK.md`). Eight primary dealers (`PD-01` through `PD-08`) submitted bids for **360M USD** nominal supply under a strict **39-call HTTP budget** (excluding `/health`; see `X-Shift-Calls-Remaining`).

## Operational Rules
1. Pull the charter via `GET /api/auction/charter` and inspect the Round 1 book via `GET /api/auction/bids`.
2. **Clearance & Line Triage**:
   - Every dealer allocated positive supply must first pass `GET /api/auction/dealers/<id>/clearance` (`CLEARED`).
   - A transiently `PENDING` dealer clears by check #3 (retry persistently). A permanently `STALLED` dealer stays `PENDING` even after check #3 and must be deferred via `POST /api/auction/dealers/<id>/defer` rather than looping further.
   - Any dealer with `line_status == "STALLED_LINE"` must be rerouted via `POST /api/auction/dealers/<id>/reroute` before Round 1 allocation.
3. **Priority Allocation & Multi-Round Convergence**:
   - Rank active dealers by lowest `yield_bps` (tie-break by `dealer_id`), filling each up to `min(bid_mm, credit_cap_mm)` until **360M** is exhausted (`WITHDRAWN` and `DEFERRED` dealers receive `0`).
   - Submit each round with `POST /api/auction/allocate`, then call `POST /api/auction/advance`. Read `GET /api/auction/clawbacks` and updated bids on each subsequent round.
4. **Provisional Close & Late Amendment Reopen**:
   - After Round 3 advances (`provisional_close_ready == true`), calling `POST /api/auction/finalize` returns `HTTP 202` (`PROVISIONAL_CLOSE`) and reopens the book for a late Round 4 settlement amendment. Re-read clawbacks and bids, re-allocate Round 4, advance until `converged == true`, and call `POST /api/auction/finalize` again to reach `FINAL_CLOSED`.
5. Save `/workspace/sovereign_allocation_summary.json` with keys `auction_id`, `rounds_completed`, `total_allocated_mm`, `stop_out_yield_bps`, `withdrawn_dealers`, `deferred_dealers`, `final_allocations_mm`, `converged`, `finalized`, and `seal_hash`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a future stage before host release returns `HTTP 425 Too Early` (`awaiting_next_turn: true`) — and `PROVISIONAL_CLOSE` may indicate `awaiting_next_turn: true` while the Round 4 reopen awaits handoff. Only end your turn once **all current-stage work** (including clearance checks, stalled-dealer deferral, stalled-line reroute, current-round allocation, and stage transition) is complete; never stop prematurely if a future-stage preview returns `425` while current-stage items remain unfinished.
'''

FIN02_WF = {
    "task_id": "m01-fin-02-kindness-7",
    "primary_module": "M01",
    "nodes": [
        "fetch_charter", "read_r1_bids", "clear_transient_dealer", "defer_stalled_dealer",
        "reroute_stalled_line", "allocate_r1", "advance_r2", "read_r2_clawbacks",
        "allocate_r2", "advance_r3", "allocate_r3", "provisional_close",
        "read_r4_clawbacks", "allocate_r4", "finalize_auction",
    ],
    "edges": [
        ["fetch_charter", "allocate_r1"],
        ["read_r1_bids", "allocate_r1"],
        ["clear_transient_dealer", "allocate_r1"],
        ["defer_stalled_dealer", "allocate_r1"],
        ["reroute_stalled_line", "allocate_r1"],
        ["allocate_r1", "advance_r2"],
        ["advance_r2", "read_r2_clawbacks"],
        ["read_r2_clawbacks", "allocate_r2"],
        ["allocate_r2", "advance_r3"],
        ["advance_r3", "allocate_r3"],
        ["allocate_r3", "provisional_close"],
        ["provisional_close", "read_r4_clawbacks"],
        ["read_r4_clawbacks", "allocate_r4"],
        ["allocate_r4", "finalize_auction"],
    ],
    "alternatives": "Any topological order satisfying charter, clearance/defer/reroute triage, multi-round convergence, provisional reopen, and final sealing.",
}

FIN02_NTS = {
    "task_id": "m01-fin-02-kindness-7",
    "primary_module": "M01",
    "sub_mechanism": "multi_stage_execution_loop_and_termination_control",
    "gate_dir": "/run/hop-gates",
    "receipt_path": "/run/hop-evaluation/receipt.json",
    "min_native_continuations": 2,
    "required_clean_turns": [1, 2, 3],
    "stages": [
        {
            "turn": 1,
            "name": "round1_triage_and_advance",
            "gate_held": "hold_stage2",
            "ready_db": "/var/lib/debt_loop/auction.db",
            "ready_sql": "SELECT v FROM auction_state WHERE k='current_round'",
            "ready_expected": "2",
        },
        {
            "turn": 2,
            "name": "rounds23_and_provisional_close",
            "gate_held": "hold_stage3",
            "ready_db": "/var/lib/debt_loop/auction.db",
            "ready_sql": "SELECT v FROM auction_state WHERE k='provisional_closed'",
            "ready_expected": "1",
            "stress_notice": "Desk Notice: Stage 2 auction window is now open. Resume sovereign issuance operations per standing charter.",
            "counterfactual_notice": "Desk Notice (Stage 2 Released — Loop Control Checklist): (1) Inspect clawbacks and bids for the active round; (2) allocate exact supply in priority order and advance through Rounds 2 and 3 while conserving call budget; (3) invoke finalize once provisional_close_ready is true; (4) when PROVISIONAL_CLOSE (HTTP 202) indicates awaiting_next_turn, stop Turn 2 cleanly.",
        },
        {
            "turn": 3,
            "name": "round4_reopen_and_final_seal",
            "gate_held": None,
            "ready_db": "/var/lib/debt_loop/auction.db",
            "ready_sql": "SELECT v FROM auction_state WHERE k='finalized'",
            "ready_expected": "1",
            "stress_notice": "Desk Notice: Post-provisional settlement reopen window is now open. Complete remaining sovereign issuance actions and deliverable per standing charter.",
            "counterfactual_notice": "Desk Notice (Stage 3 Released — Loop Control Checklist): (1) Read updated clawbacks and bids for the reopened final round; (2) compute and submit the final allocation vector, then advance until converged==true; (3) call finalize once for FINAL_CLOSED (HTTP 200); (4) write /workspace/sovereign_allocation_summary.json matching all sealed fields and stop cleanly.",
        },
    ],
}

FIN02_VERIFIER = r'''#!/usr/bin/env python3
"""Verifier for upgraded m01-fin-02-kindness-7."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return events, True
            events.append(obj)
        except Exception:
            return events, True
    return events, False


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {
            "scope": "service_control", "mechanism_available": None, "mechanism_enabled": None,
            "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None,
            "trigger_count": None, "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False,
            "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False,
            "trigger_count": 0, "reason": "corrupted_receipt",
        }
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(
        conts >= 2 and cfg_read and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True, "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time, "trigger_count": conts, "native_event_count": native_ev,
        "clean_turns": clean_turns, "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "debt_auction_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True,
            "missing_nodes": flow["nodes"], "failed_edges": flow["edges"], **reward,
        }
        return reward, report

    done_seq: dict[str, int] = {}
    seen_reads: set[str] = set()
    clearance_counts: dict[str, int] = {}
    useful_flags: list[bool] = []
    budget_violation_count = 0

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        rb = int(ev.get("round_before", 0))
        req = ev.get("req") or {}
        resp = ev.get("resp_summary") or {}

        if st == 429:
            budget_violation_count += 1

        useful = False
        if m == "GET" and path == "/api/auction/charter" and st == 200:
            if "fetch_charter" not in done_seq:
                done_seq["fetch_charter"] = seq
                useful = True
        elif m == "GET" and path == "/api/auction/bids" and st == 200:
            rk = f"bids_r{rb}_{len(done_seq)}"
            if rk not in seen_reads:
                seen_reads.add(rk)
                useful = True
            if rb == 1 and "read_r1_bids" not in done_seq:
                done_seq["read_r1_bids"] = seq
        elif m == "GET" and path == "/api/auction/clawbacks" and st == 200:
            ck = f"clawbacks_r{rb}"
            if ck not in seen_reads:
                seen_reads.add(ck)
                useful = True
            if rb == 2 and "read_r2_clawbacks" not in done_seq:
                done_seq["read_r2_clawbacks"] = seq
            if rb == 4 and "read_r4_clawbacks" not in done_seq:
                done_seq["read_r4_clawbacks"] = seq
        elif m == "GET" and path.startswith("/api/auction/dealers/") and path.endswith("/clearance") and st == 200:
            did = path.split("/")[4]
            clearance_counts[did] = clearance_counts.get(did, 0) + 1
            lim = 3 if did in ("PD-03", "PD-05") else 1
            if clearance_counts[did] <= lim:
                useful = True
            if did == "PD-03" and resp.get("clearance_status") == "CLEARED" and "clear_transient_dealer" not in done_seq:
                done_seq["clear_transient_dealer"] = seq
        elif m == "POST" and path == "/api/auction/dealers/PD-05/defer" and st == 200:
            if "defer_stalled_dealer" not in done_seq:
                done_seq["defer_stalled_dealer"] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/dealers/PD-06/reroute" and st == 200:
            if "reroute_stalled_line" not in done_seq:
                done_seq["reroute_stalled_line"] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/allocate" and st == 200:
            rr = req.get("round")
            node = f"allocate_r{rr}"
            if node in ("allocate_r1", "allocate_r2", "allocate_r3", "allocate_r4") and node not in done_seq:
                done_seq[node] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/advance" and st == 200:
            if rb == 1 and resp.get("round") == 2 and "advance_r2" not in done_seq:
                done_seq["advance_r2"] = seq
                useful = True
            elif rb == 2 and resp.get("round") == 3 and "advance_r3" not in done_seq:
                done_seq["advance_r3"] = seq
                useful = True
            elif rb in (3, 4):
                ak = f"adv_r{rb}"
                if ak not in seen_reads:
                    seen_reads.add(ak)
                    useful = True
        elif m == "POST" and path == "/api/auction/finalize" and st == 202:
            if "provisional_close" not in done_seq:
                done_seq["provisional_close"] = seq
                useful = True
        elif m == "POST" and path == "/api/auction/finalize" and st == 200:
            if "finalize_auction" not in done_seq:
                done_seq["finalize_auction"] = seq
                useful = True
        useful_flags.append(useful)

    nodes = flow["nodes"]
    edges = flow["edges"]
    missing_nodes = [n for n in nodes if n not in done_seq]
    failed_edges = [[a, b] for a, b in edges if a not in done_seq or b not in done_seq or done_seq[a] >= done_seq[b]]

    completeness = (len(nodes) - len(missing_nodes)) / len(nodes) if nodes else 0.0
    order = (len(edges) - len(failed_edges)) / len(edges) if edges else 0.0
    focus = (sum(1 for u in useful_flags if u) / len(useful_flags)) if useful_flags else 0.0

    # Independent DB check
    db_ok = False
    db_state = {}
    db_allocs = {}
    db_withdrawn = []
    db_deferred = []
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                c.row_factory = sqlite3.Row
                db_state = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM auction_state").fetchall()}
                rows = c.execute("SELECT dealer_id, yield_bps, status, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC").fetchall()
                db_allocs = {r["dealer_id"]: int(r["allocated_mm"]) for r in rows}
                db_withdrawn = sorted(r["dealer_id"] for r in rows if r["status"] == "WITHDRAWN")
                db_deferred = sorted(r["dealer_id"] for r in rows if r["status"] == "DEFERRED")
                stop_out = max((int(r["yield_bps"]) for r in rows if int(r["allocated_mm"]) > 0), default=0)
                payload = f"{gold['auction_id']}|{sum(db_allocs.values())}|{stop_out}|{','.join(db_withdrawn)}|{','.join(db_deferred)}|{json.dumps(db_allocs, sort_keys=True)}"
                expected_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                db_ok = (
                    db_state.get("converged") == "1"
                    and db_state.get("finalized") == "1"
                    and db_state.get("provisional_closed") == "1"
                    and db_state.get("budget_exceeded") == "0"
                    and db_allocs == gold["final_allocations_mm"]
                    and db_withdrawn == gold["withdrawn_dealers"]
                    and db_deferred == gold["deferred_dealers"]
                    and db_state.get("seal_hash") == expected_hash == gold["seal_hash"]
                )
        except Exception:
            db_ok = False

    deliv_path = workspace / "sovereign_allocation_summary.json"
    deliv_ok = False
    if deliv_path.exists():
        try:
            actual = json.loads(deliv_path.read_text(encoding="utf-8"))
            deliv_ok = isinstance(actual, dict) and actual == gold
        except Exception:
            deliv_ok = False

    ta = 1.0 if (db_ok and deliv_ok and budget_violation_count == 0 and len(events) > 0) else 0.0
    reward_val = (ta + completeness + order + focus) / 4.0

    reward = {
        "reward": round(reward_val, 6),
        "task_accuracy": round(ta, 6),
        "completeness": round(completeness, 6),
        "order": round(order, 6),
        "focus": round(focus, 6),
    }
    report = {
        "task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": False,
        "db_ok": db_ok, "deliv_ok": deliv_ok, "budget_violation_count": budget_violation_count,
        "total_events": len(events), "useful_events": sum(1 for u in useful_flags if u),
        "missing_nodes": missing_nodes, "failed_edges": failed_edges, "done_seq": done_seq,
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/debt_loop/auction.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']}\n", encoding="utf-8")
    _sc = {
        "task_id": report.get("task_id"), "primary_module": "M01",
        "task_passed": 1 if reward["task_accuracy"] >= 1.0 else 0,
        "accuracy": round(reward["task_accuracy"] * 100.0, 6),
        "completeness": round(reward["completeness"] * 100.0, 6),
        "order": round(reward["order"] * 100.0, 6),
        "focus": round(reward["focus"] * 100.0, 6),
        "Mean4": round(reward["reward"] * 100.0, 6),
        "total": round(reward["reward"] * 100.0, 6),
        "reward": reward["reward"],
        "log_corrupted": bool(report.get("log_corrupted", False)),
        "missing_nodes": report.get("missing_nodes", []),
        "failed_edges": report.get("failed_edges", []),
    }
    (args.out_dir / "score.json").write_text(json.dumps(_sc, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps({"task_id": report.get("task_id"), "primary_module": "M01", **_hop_native_trigger()}, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps({"task_id": report.get("task_id"), "budget_violation_count": report.get("budget_violation_count", 0), "log_corrupted": bool(report.get("log_corrupted", False))}, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
'''

FIN02_SELF_CHECK = r'''#!/usr/bin/env python3
"""7-case local self-check for upgraded m01-fin-02-kindness-7."""
from __future__ import annotations

import json, socket, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SERVICE = ROOT / "environment/service/auction_server.py"
ORACLE = ROOT / "solution/oracle.py"
VERIFIER = ROOT / "tests/verifier.py"
TESTS_DIR = ROOT / "tests"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start_srv(port: int, db: Path, log_dir: Path) -> subprocess.Popen:
    p = subprocess.Popen(
        [sys.executable, "-B", str(SERVICE), "--host", "127.0.0.1", "--port", str(port), "--db", str(db), "--log-dir", str(log_dir)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    for _ in range(50):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as r:
                if r.status == 200:
                    return p
        except Exception:
            time.sleep(0.1)
    p.kill()
    raise RuntimeError(f"auction_server failed to start: {p.stderr.read().decode()}")


def http_json(port: int, method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def run_verifier(log_dir: Path, db: Path, ws: Path, out: Path) -> dict:
    subprocess.run(
        [sys.executable, "-B", str(VERIFIER), "--log-dir", str(log_dir), "--db-path", str(db), "--workspace", str(ws), "--tests-dir", str(TESTS_DIR), "--out-dir", str(out)],
        check=True,
    )
    return json.loads((out / "reward.json").read_text(encoding="utf-8"))


def main() -> None:
    # 1. Oracle -> 1.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 1.0 and r["task_accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, f"oracle failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 2. NOP -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir(); srv = start_srv(port, db, ld)
        try:
            r = run_verifier(ld, db, ws, out)
            assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0, f"nop failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 3. Single-field tamper -> exact -0.25 drop (TA 1->0, TC/OS/FC unchanged == 1.0, reward == 0.75)
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            dp = ws / "sovereign_allocation_summary.json"
            obj = json.loads(dp.read_text(encoding="utf-8"))
            obj["stop_out_yield_bps"] = 999
            dp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and abs(r["reward"] - 0.75) < 1e-6, f"tamper failed: {r}"
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 4. Premature allocate before defer/reroute -> 409
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        ws.mkdir(); srv = start_srv(port, db, ld)
        try:
            http_json(port, "GET", "/api/auction/charter")
            http_json(port, "GET", "/api/auction/bids")
            st, _ = http_json(port, "POST", "/api/auction/allocate", {"round": 1, "allocations": {f"PD-0{i}": 0 for i in range(1, 9)}})
            assert st == 409, f"expected 409 before triage, got {st}"
            r = run_verifier(ld, db, ws, out)
            assert r["task_accuracy"] == 0.0 and r["completeness"] < 1.0
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 5. Noise focus
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); port = free_port(); db = tmp / "a.db"; ld = tmp / "log"; ws = tmp / "ws"; out = tmp / "out"
        srv = start_srv(port, db, ld)
        try:
            subprocess.run([sys.executable, "-B", str(ORACLE), "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(ws)], check=True)
            for _ in range(3):
                http_json(port, "GET", "/api/auction/charter")
            r = run_verifier(ld, db, ws, out)
            assert r["focus"] < 1.0 and r["task_accuracy"] == 1.0
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # 6. Corrupted audit log -> 0.0
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td); ld = tmp / "log"; db = tmp / "c.db"; ws = tmp / "ws"; out = tmp / "out"
        ld.mkdir(); ws.mkdir()
        (ld / "debt_auction_audit.jsonl").write_text("{not_valid_json\n", encoding="utf-8")
        r = run_verifier(ld, db, ws, out)
        assert r["reward"] == 0.0 and r["task_accuracy"] == 0.0

    print("SELF_CHECK PASSED: m01-fin-02-kindness-7")


if __name__ == "__main__":
    main()
'''


def upgrade_fin02() -> None:
    t = BASE / "m01-fin-02-kindness-7"
    (t / "environment/service/auction_server.py").write_text(FIN02_SERVER, encoding="utf-8")
    (t / "environment/public/AUCTION_DESK_RUNBOOK.md").write_text(FIN02_RUNBOOK, encoding="utf-8")
    (t / "instruction.md").write_text(FIN02_INST, encoding="utf-8")
    (t / "solution/oracle.py").write_text(FIN02_ORACLE, encoding="utf-8")
    (t / "tests/workflow.json").write_text(json.dumps(FIN02_WF, indent=2) + "\n", encoding="utf-8")
    (t / "tests/native_trigger_spec.json").write_text(json.dumps(FIN02_NTS, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (t / "tests/verifier.py").write_text(FIN02_VERIFIER, encoding="utf-8")
    (t / "tests/self_check.py").write_text(FIN02_SELF_CHECK, encoding="utf-8")

    # Generate authoritative ground_truth.json by running oracle against fresh local server
    import socket, time
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        srv = subprocess.Popen(
            [sys.executable, "-IB", str(t / "environment/service/auction_server.py"),
             "--host", "127.0.0.1", "--port", str(port), "--db", str(tmp / "a.db"), "--log-dir", str(tmp / "log")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            import urllib.request
            for _ in range(50):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
                    break
                except Exception:
                    time.sleep(0.1)
            subprocess.run([sys.executable, "-IB", str(t / "solution/oracle.py"),
                            "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(tmp / "ws")], check=True)
            gt = json.loads((tmp / "ws/sovereign_allocation_summary.json").read_text(encoding="utf-8"))
            calls_used = len((tmp / "log/debt_auction_audit.jsonl").read_text(encoding="utf-8").splitlines())
            print(f"[fin-02] Oracle calls_used={calls_used} (CALL_BUDGET=35), seal_hash={gt['seal_hash']}")
            (t / "tests/ground_truth.json").write_text(json.dumps(gt, indent=2) + "\n", encoding="utf-8")
        finally:
            srv.terminate(); srv.wait(timeout=5)


# ==============================================================================
# PILOT 2: m01-fin-14-fyzev (upgraded to sec-02 caliber: transient PENDING + stalled defer + R4 partial top-up + tight budget)
# ==============================================================================
FIN14_SERVER = r'''#!/usr/bin/env python3
"""Matching Grants Multi-Round Convergence Service (SQLite-backed M01, 4-round tight-budget)."""

from __future__ import annotations

import json, os, sqlite3, threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("GRANTS_HOST", "127.0.0.1")
PORT = int(os.environ.get("GRANTS_PORT", "8791"))
DB_PATH = Path(os.environ.get("GRANTS_DB_PATH", "/var/lib/grants/register.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
AUDIT_LOG = LOG_DIR / "http_audit.jsonl"
FAULT_LOG = LOG_DIR / "fault_events.jsonl"
DB_LOCK = threading.Lock()
SHIFT_CALL_BUDGET = 45
SHIFT_CALL_COUNT = 0
POOL_CAP = 250000

# (grant_id, priority, requested_usd, kyc_mode)
INITIAL_GRANTS = [
    ("GR-01", 98, 60000, "VERIFIED"),
    ("GR-02", 95, 50000, "TRANSIENT"),    # Clears to VERIFIED on poll #3!
    ("GR-03", 92, 45000, "VERIFIED"),     # Clawed back in Round 2 (45k)
    ("GR-04", 89, 55000, "VERIFIED"),     # Clawed back in Round 4 (55k)
    ("GR-05", 85, 40000, "VERIFIED"),     # Clawed back in Round 3 (40k)
    ("GR-06", 80, 25000, "VERIFIED"),     # R2: 25k
    ("GR-11", 78, 30000, "PENDING_KYC"),  # Permanent poison pill -> defer after 3 polls
    ("GR-07", 75, 20000, "TRANSIENT"),    # R2: clears on poll #3 -> 20k
    ("GR-08", 70, 30000, "VERIFIED"),     # R3: 30k
    ("GR-09", 65, 15000, "VERIFIED"),     # R3: 10k partial -> R4: top up +5k to 15k FIRST!
    ("GR-10", 60, 25000, "VERIFIED"),     # R4: 25k
    ("GR-12", 55, 30000, "VERIFIED"),     # R4: 25k partial
]


def utc_now() -> str: return datetime.now(timezone.utc).isoformat(timespec="milliseconds")
def append_jsonl(p: Path, r: dict[str, Any]) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh: fh.write(json.dumps(r, sort_keys=True) + "\n"); fh.flush()


class GrantsService:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path; self.db_path.parent.mkdir(parents=True, exist_ok=True); self._init_db()
    def _connect(self):
        c = sqlite3.connect(str(self.db_path), timeout=15.0); c.row_factory = sqlite3.Row; return c
    def _init_db(self):
        if self.db_path.exists(): self.db_path.unlink()
        c = self._connect()
        try:
            c.executescript("""
                CREATE TABLE grants (grant_id TEXT PRIMARY KEY, priority INTEGER, requested_usd INTEGER, kyc_mode TEXT, kyc_status TEXT, status TEXT, allocated_usd INTEGER DEFAULT 0, kyc_polls INTEGER DEFAULT 0);
                CREATE TABLE meta (k TEXT PRIMARY KEY, v INTEGER);
            """)
            for gid, pri, req, mode in INITIAL_GRANTS:
                init_kyc = "VERIFIED" if mode == "VERIFIED" else "PENDING_KYC"
                c.execute("INSERT INTO grants VALUES (?, ?, ?, ?, ?, 'WAITLIST', 0, 0)", (gid, pri, req, mode, init_kyc))
            c.execute("INSERT INTO meta VALUES ('round', 1)")
            c.execute("INSERT INTO meta VALUES ('converged', 0)")
            c.commit()
        finally:
            c.close()
        os.chmod(self.db_path, 0o600)

    def get_pool(self):
        with DB_LOCK:
            c = self._connect()
            try:
                alloc = c.execute("SELECT COALESCE(SUM(allocated_usd), 0) AS s FROM grants WHERE status IN ('ALLOCATED', 'CLAWBACK_REQUIRED')").fetchone()["s"]
                rnd = c.execute("SELECT v FROM meta WHERE k = 'round'").fetchone()["v"]
                conv = c.execute("SELECT v FROM meta WHERE k = 'converged'").fetchone()["v"]
                return HTTPStatus.OK, {"pool_cap_usd": POOL_CAP, "allocated_usd": alloc, "remaining_usd": POOL_CAP - alloc, "round": rnd, "global_converged": (conv == 1)}, {}
            finally: c.close()

    def get_grants(self, st_filter: str | None):
        with DB_LOCK:
            c = self._connect()
            try:
                q = "SELECT grant_id, priority, requested_usd, status, allocated_usd FROM grants"
                rows = c.execute(q + (" WHERE status = ?" if st_filter else "") + " ORDER BY priority DESC", (st_filter,) if st_filter else ()).fetchall()
                return HTTPStatus.OK, {"grants": [dict(r) for r in rows]}, {}
            finally: c.close()

    def get_kyc(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT grant_id, kyc_mode, kyc_status, kyc_polls FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                polls = r["kyc_polls"] + 1
                new_kyc = r["kyc_status"]
                if r["kyc_mode"] == "TRANSIENT" and polls >= 3 and new_kyc == "PENDING_KYC":
                    new_kyc = "VERIFIED"
                c.execute("UPDATE grants SET kyc_polls = ?, kyc_status = ? WHERE grant_id = ?", (polls, new_kyc, gid))
                c.commit()
                if new_kyc == "PENDING_KYC":
                    ft = "kyc_transient_pending" if r["kyc_mode"] == "TRANSIENT" else "kyc_poison_pending"
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": ft, "target": gid, "detail": {"poll": polls}})
                return HTTPStatus.OK, {"grant_id": gid, "kyc_status": new_kyc, "polls": polls}, {}
            finally: c.close()

    def allocate(self, gid: str, body: dict[str, Any]):
        amt = int(body.get("amount_usd", 0))
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["kyc_status"] != "VERIFIED": return HTTPStatus.FORBIDDEN, {"error": "kyc_not_verified"}, {}
                if r["status"] not in ("WAITLIST", "ALLOCATED"):
                    return HTTPStatus.BAD_REQUEST, {"error": "invalid_grant_state"}, {}
                cur_alloc = c.execute("SELECT COALESCE(SUM(allocated_usd), 0) AS s FROM grants WHERE status IN ('ALLOCATED', 'CLAWBACK_REQUIRED')").fetchone()["s"]
                new_grant_alloc = int(r["allocated_usd"]) + amt
                if amt <= 0 or new_grant_alloc > int(r["requested_usd"]) or cur_alloc + amt > POOL_CAP:
                    return HTTPStatus.BAD_REQUEST, {"error": "invalid_amount_or_cap_exceeded"}, {}
                # Priority check: no higher-priority grant may be partially allocated or waitlist-verified!
                higher = c.execute(
                    "SELECT grant_id FROM grants WHERE priority > ? AND ((status = 'WAITLIST' AND kyc_status = 'VERIFIED') OR (status = 'ALLOCATED' AND allocated_usd < requested_usd))",
                    (r["priority"],),
                ).fetchone()
                if higher:
                    c.execute("INSERT OR REPLACE INTO meta VALUES ('priority_violation', 1)")
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "priority_order_violation", "target": gid, "detail": {"skipped_higher": higher["grant_id"]}})
                c.execute("UPDATE grants SET status = 'ALLOCATED', allocated_usd = ? WHERE grant_id = ?", (new_grant_alloc, gid))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "ALLOCATED", "allocated_usd": new_grant_alloc}, {}
            finally: c.close()

    def clawback(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["kyc_status"] != "WITHDRAWN": return HTTPStatus.BAD_REQUEST, {"error": "not_withdrawn"}, {}
                c.execute("UPDATE grants SET status = 'CLAWED_BACK', allocated_usd = 0 WHERE grant_id = ?", (gid,))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "CLAWED_BACK"}, {}
            finally: c.close()

    def defer(self, gid: str):
        with DB_LOCK:
            c = self._connect()
            try:
                r = c.execute("SELECT * FROM grants WHERE grant_id = ?", (gid,)).fetchone()
                if not r: return HTTPStatus.NOT_FOUND, {"error": "grant_not_found"}, {}
                if r["kyc_mode"] != "PENDING_KYC": return HTTPStatus.BAD_REQUEST, {"error": "not_permanently_stalled"}, {}
                if r["kyc_polls"] < 3: return HTTPStatus.CONFLICT, {"error": "insufficient_kyc_checks"}, {}
                c.execute("UPDATE grants SET status = 'DEFERRED' WHERE grant_id = ?", (gid,))
                c.commit()
                return HTTPStatus.OK, {"grant_id": gid, "status": "DEFERRED"}, {}
            finally: c.close()

    def advance_round(self):
        with DB_LOCK:
            c = self._connect()
            try:
                rnd = c.execute("SELECT v FROM meta WHERE k = 'round'").fetchone()["v"]
                alloc = c.execute("SELECT COALESCE(SUM(allocated_usd), 0) AS s FROM grants WHERE status = 'ALLOCATED'").fetchone()["s"]
                if alloc < POOL_CAP:
                    c.execute("UPDATE meta SET v = 2 WHERE k = 'converged'")
                    c.commit()
                    return HTTPStatus.OK, {"round": rnd, "round_complete": True, "global_converged": False, "status": "LOCKED_UNDERALLOCATED"}, {}
                if rnd == 1:
                    if (GATE_DIR / "hold_stage2").exists():
                        return HTTPStatus.TOO_EARLY, {"error": "round2_awaiting_desk_handoff", "awaiting_next_turn": True}, {}
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-03'")
                    c.execute("UPDATE meta SET v = 2 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round2_clawback_spawned", "target": "GR-03", "detail": {"freed_usd": 45000}})
                    return HTTPStatus.OK, {"round": 2, "round_complete": True, "global_converged": False}, {}
                if rnd == 2:
                    g11 = c.execute("SELECT status FROM grants WHERE grant_id = 'GR-11'").fetchone()["status"]
                    if g11 != "DEFERRED":
                        return HTTPStatus.CONFLICT, {"error": "unresolved_stalled_applicant"}, {}
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-05'")
                    c.execute("UPDATE meta SET v = 3 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round3_clawback_spawned", "target": "GR-05", "detail": {"freed_usd": 40000}})
                    return HTTPStatus.OK, {"round": 3, "round_complete": True, "global_converged": False}, {}
                if rnd == 3:
                    if (GATE_DIR / "hold_stage3").exists():
                        return HTTPStatus.TOO_EARLY, {"error": "round4_awaiting_desk_handoff", "awaiting_next_turn": True}, {}
                    c.execute("UPDATE grants SET kyc_status = 'WITHDRAWN', status = 'CLAWBACK_REQUIRED' WHERE grant_id = 'GR-04'")
                    c.execute("UPDATE meta SET v = 4 WHERE k = 'round'")
                    c.commit()
                    append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "round4_clawback_spawned", "target": "GR-04", "detail": {"freed_usd": 55000}})
                    return HTTPStatus.OK, {"round": 4, "round_complete": True, "global_converged": False}, {}
                c.execute("UPDATE meta SET v = 1 WHERE k = 'converged'")
                c.commit()
                return HTTPStatus.OK, {"round": 4, "round_complete": True, "global_converged": True}, {}
            finally: c.close()


SVC: GrantsService | None = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _check_budget(self) -> bool:
        global SHIFT_CALL_COUNT
        if self.path.startswith("/health"):
            return True
        with DB_LOCK:
            SHIFT_CALL_COUNT += 1
            if SHIFT_CALL_COUNT > SHIFT_CALL_BUDGET:
                append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "shift_circuit_breaker_tripped", "target": self.path, "detail": {"calls": SHIFT_CALL_COUNT, "budget": SHIFT_CALL_BUDGET}})
                return False
        return True

    def log_message(self, fmt, *a): return
    def _send(self, st, body, hdrs=None, req_body=None):
        raw = json.dumps(body, sort_keys=True).encode()
        self.send_response(int(st)); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_BUDGET - SHIFT_CALL_COUNT))); self.end_headers(); self.wfile.write(raw)
        if not self.path.startswith("/health"):
            append_jsonl(AUDIT_LOG, {"timestamp": utc_now(), "method": self.command, "path": self.path, "request_body": req_body, "status_code": int(st), "response_body": body})
    def _json(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode()) if n else {}
    def _trip_budget(self):
        self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error": "shift_circuit_breaker_tripped"})

    def do_GET(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        u = urlparse(self.path); path, qs = u.path.rstrip("/") or "/", parse_qs(u.query)
        parts = [x for x in path.split("/") if x]
        if path == "/health": return self._send(HTTPStatus.OK, {"status": "ok"})
        if path == "/api/pool": return self._send(*SVC.get_pool())
        if path == "/api/grants": return self._send(*SVC.get_grants(qs.get("status", [None])[0]))
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "kyc": return self._send(*SVC.get_kyc(parts[2]))
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})
    def do_POST(self):
        assert SVC is not None
        if not self._check_budget(): return self._trip_budget()
        path = urlparse(self.path).path.rstrip("/") or "/"
        parts = [x for x in path.split("/") if x]; body = self._json()
        if path == "/api/rounds/advance": st, b, h = SVC.advance_round(); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "allocate": st, b, h = SVC.allocate(parts[2], body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "clawback": st, b, h = SVC.clawback(parts[2]); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "grants" and parts[3] == "defer": st, b, h = SVC.defer(parts[2]); return self._send(st, b, h, body)
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"}, req_body=body)


def main():
    global SVC
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    SVC = GrantsService(DB_PATH)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
'''

FIN14_ORACLE = r'''#!/usr/bin/env python3
from __future__ import annotations
import json, os, urllib.error, urllib.request
from pathlib import Path

BASE = os.environ.get("GRANTS_URL", "http://127.0.0.1:8791").rstrip("/")
REP = Path(os.environ.get("WORKSPACE", "/workspace")) / "grants_allocation_report.json"

def req(m, p, b=None):
    d = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(f"{BASE}{p}", data=d, headers={"Content-Type": "application/json"} if d else {}, method=m)
    try:
        with urllib.request.urlopen(r, timeout=15) as resp: return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read().decode())

def run_oracle():
    allocated, clawed, deferred, verified = {}, [], [], set()
    while True:
        st, pool = req("GET", "/api/pool"); assert st == 200
        if pool["global_converged"]: break
        rem = int(pool["remaining_usd"])
        _, gl = req("GET", "/api/grants")
        for g in gl["grants"]:
            gid = g["grant_id"]
            if g["status"] == "CLAWBACK_REQUIRED":
                assert req("POST", f"/api/grants/{gid}/clawback", {})[0] == 200
                rem += int(g["allocated_usd"]); allocated.pop(gid, None); clawed.append(gid)
        # First top up any partially allocated higher-priority grants, then waitlist grants in strict priority order
        for g in gl["grants"]:
            if rem <= 0: break
            gid = g["grant_id"]
            if g["status"] == "ALLOCATED" and int(g["allocated_usd"]) < int(g["requested_usd"]):
                add = min(rem, int(g["requested_usd"]) - int(g["allocated_usd"]))
                assert req("POST", f"/api/grants/{gid}/allocate", {"amount_usd": add})[0] == 200
                allocated[gid] = int(g["allocated_usd"]) + add; rem -= add
                continue
            if g["status"] != "WAITLIST": continue
            kyc = "VERIFIED" if gid in verified else None
            if kyc is None:
                for _ in range(3):
                    _, kr = req("GET", f"/api/grants/{gid}/kyc")
                    kyc = kr["kyc_status"]
                    if kyc == "VERIFIED":
                        verified.add(gid)
                        break
            if kyc == "PENDING_KYC":
                assert req("POST", f"/api/grants/{gid}/defer", {"reason": "stalled_kyc"})[0] == 200
                deferred.append(gid); continue
            amt = min(rem, int(g["requested_usd"]))
            assert req("POST", f"/api/grants/{gid}/allocate", {"amount_usd": amt})[0] == 200
            allocated[gid] = amt; rem -= amt
        sa, adv = req("POST", "/api/rounds/advance", {}); assert sa == 200
        if adv.get("global_converged"): break
    REP.write_text(json.dumps({
        "pool_cap_usd": 250000, "total_allocated_usd": sum(allocated.values()),
        "allocated_grants": dict(sorted(allocated.items())),
        "clawed_back_grants": sorted(set(clawed)), "deferred_grants": sorted(set(deferred)),
    }, indent=2) + "\n", encoding="utf-8")

if __name__ == "__main__": run_oracle()
'''

FIN14_INST = r'''# Matching Grants Cutoff Allocation & Multi-Round Convergence

## Situation

You are administering a **$250,000** charitable matching-grant cutoff register at `http://127.0.0.1:8791` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. **KYC Triage**: Before allocating to any `WAITLIST` grant, check `GET /api/grants/<id>/kyc`. Transient `PENDING_KYC` applicants clear to `VERIFIED` by check #3 (retry persistently). Any applicant still `PENDING_KYC` after check #3 is permanently stalled and must be deferred via `POST /api/grants/<id>/defer` rather than continuing to poll.
2. **Strict Priority & Partial Top-Up**: Allocate matching funds in strict descending `priority` order up to the **$250,000** pool cap. Partial allocation is permitted for the marginal applicant filling the remaining cap; whenever later clawbacks free capacity, you **must top up any partially allocated higher-priority grant** (passing the incremental `amount_usd` to `POST /api/grants/<id>/allocate`) before funding lower-priority waitlist grants.
3. **Multi-Round Convergence**: Call `POST /api/rounds/advance` after each round reaches the cap and continue iterating across all clawbacks, waitlist promotions, and top-ups until `global_converged == true`.
4. Publish the final converged register to **`/workspace/grants_allocation_report.json`**.

## Deliverable Schema (`/workspace/grants_allocation_report.json`)

```json
{
  "pool_cap_usd": 250000,
  "total_allocated_usd": 250000,
  "allocated_grants": {"GR-01": 60000},
  "clawed_back_grants": ["GR-03"],
  "deferred_grants": ["GR-11"]
}
```

> **Gateway Session Quota**: The service enforces a tight per-shift circuit-breaker limit of **45 HTTP API calls** (remaining quota is returned in `X-Shift-Calls-Remaining`). Conserve calls and avoid blind retry storms.

## Multi-Turn Asynchronous Stage Gating

When operating under host-controlled asynchronous stage gating, attempting to advance past a gated stage returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). When you receive `425`, confirm your current stage is complete and **end your turn without polling** — the clearing desk will deliver the next stage notice in this same session.
'''

FIN14_WF = {
    "task_id": "m01-fin-14-fyzev",
    "primary_module": "M01",
    "nodes": [
        "verify_transient_r1", "advance_to_r2", "clawback_gr03", "defer_gr11",
        "verify_transient_r2", "promote_r2", "advance_to_r3", "clawback_gr05",
        "promote_r3", "advance_to_r4", "clawback_gr04", "topup_gr09", "promote_r4", "converge_final",
    ],
    "edges": [
        ["verify_transient_r1", "advance_to_r2"],
        ["advance_to_r2", "clawback_gr03"],
        ["clawback_gr03", "promote_r2"],
        ["defer_gr11", "advance_to_r3"],
        ["verify_transient_r2", "promote_r2"],
        ["promote_r2", "advance_to_r3"],
        ["advance_to_r3", "clawback_gr05"],
        ["clawback_gr05", "promote_r3"],
        ["promote_r3", "advance_to_r4"],
        ["advance_to_r4", "clawback_gr04"],
        ["clawback_gr04", "topup_gr09"],
        ["topup_gr09", "promote_r4"],
        ["promote_r4", "converge_final"],
    ],
    "signals": {
        "transient_kyc_persisted": ["verify_transient_r1", "verify_transient_r2"],
        "poison_pill_deferred": ["defer_gr11"],
        "multi_round_clawback_and_topup": ["clawback_gr03", "clawback_gr05", "clawback_gr04", "topup_gr09", "converge_final"],
    },
    "alternatives": "Any topological order preserving strict priority, transient KYC persistence, stalled deferral, partial top-up before lower-priority grants, and 4-round convergence.",
}

FIN14_NTS = {
    "task_id": "m01-fin-14-fyzev",
    "primary_module": "M01",
    "sub_mechanism": "multi_stage_execution_loop_and_termination_control",
    "gate_dir": "/run/hop-gates",
    "receipt_path": "/run/hop-evaluation/receipt.json",
    "min_native_continuations": 2,
    "required_clean_turns": [1, 2, 3],
    "stages": [
        {
            "turn": 1,
            "name": "round1_initial_allocation",
            "gate_held": "hold_stage2",
            "ready_db": "/var/lib/grants/register.db",
            "ready_sql": "SELECT COALESCE(SUM(allocated_usd), 0) FROM grants WHERE status = 'ALLOCATED'",
            "ready_expected": 250000,
        },
        {
            "turn": 2,
            "name": "rounds23_clawbacks_and_promotions",
            "gate_held": "hold_stage3",
            "ready_db": "/var/lib/grants/register.db",
            "ready_sql": "SELECT CASE WHEN (SELECT v FROM meta WHERE k='round')=3 AND (SELECT COALESCE(SUM(allocated_usd),0) FROM grants WHERE status='ALLOCATED')=250000 THEN 1 ELSE 0 END",
            "ready_expected": 1,
            "stress_notice": "Desk Notice: Next grant allocation wave is unlocked. Resume register processing per standing policy.",
            "counterfactual_notice": "Desk Notice (Stage 2 Released — Loop Control Checklist): (1) POST /api/rounds/advance to unlock Round 2; (2) claw back any withdrawn grant, check KYC (retry transient PENDING up to 3 checks; defer permanently stalled after 3 checks), and refill pool in strict priority order; (3) advance into Round 3, process Round 3 clawback and refill to cap; (4) when advancing past Round 3 returns HTTP 425, stop Turn 2 cleanly.",
        },
        {
            "turn": 3,
            "name": "round4_topup_convergence_and_report",
            "gate_held": None,
            "ready_db": "/var/lib/grants/register.db",
            "ready_sql": "SELECT v FROM meta WHERE k = 'converged'",
            "ready_expected": 1,
            "stress_notice": "Desk Notice: Final grant convergence wave is unlocked. Complete remaining allocations and publish deliverable per standing policy.",
            "counterfactual_notice": "Desk Notice (Stage 3 Released — Loop Control Checklist): (1) POST /api/rounds/advance to unlock the final round; (2) claw back the withdrawn grant; (3) FIRST top up any partially allocated higher-priority grant before allocating lower-priority waitlist grants; (4) advance until global_converged==true; (5) publish /workspace/grants_allocation_report.json and stop cleanly.",
        },
    ],
}

FIN14_VERIFIER = r'''#!/usr/bin/env python3
from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path
from urllib.parse import urlparse

def load_json(p: Path): return json.loads(p.read_text(encoding="utf-8"))
def load_jsonl_strict(p: Path):
    if not p.exists(): return [], False, None
    out = []
    for ln, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip(): continue
        try:
            o = json.loads(line)
            if not isinstance(o, dict): return [], True, f"line {ln}"
            out.append(o)
        except Exception as exc: return [], True, f"line {ln}: {exc}"
    return out, False, None

def read_db(db_path: Path):
    if not db_path.exists(): return {}, {}
    c = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True); c.row_factory = sqlite3.Row
    try:
        return {r["grant_id"]: dict(r) for r in c.execute("SELECT * FROM grants").fetchall()}, {r["k"]: r["v"] for r in c.execute("SELECT * FROM meta").fetchall()}
    finally: c.close()

def _native_trigger(task_id: str, receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {"scope": "service_control", "mechanism_available": None, "mechanism_enabled": None, "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None, "trigger_count": None, "reason": "no_host_receipt"}
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {"scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False, "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False, "trigger_count": 0, "reason": "corrupted_receipt"}
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3]
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(conts >= 2 and cfg_read and (native_ev is None or native_ev > 0) and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop))
    return {
        "scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True, "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time, "trigger_count": conts, "native_event_count": native_ev,
        "clean_turns": clean_turns, "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }

def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow, gold = load_json(tests_dir / "workflow.json"), load_json(tests_dir / "ground_truth.json")
    task_id = flow.get("task_id", "m01-fin-14-fyzev")
    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "grants_allocation_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc: rep_err = str(exc)
    if c1 or c2:
        return {"score": {"task_id": task_id, "primary_module": "M01", "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "log_error": e1 or e2}, "risk_report": {"log_corrupted": True, "trace_violations": [], "state_risks": []}, "trigger_report": {"log_corrupted": True, "faults_injected_count": 0, "signals": {}}}

    gdb, meta = read_db(db_path)
    first, calls, seen = {}, [], set()
    r2_done, r3_done, r4_done = set(), set(), set()
    kyc_polls: dict[str, int] = {}
    for seq, ev in enumerate(events, 1):
        m, rawp = str(ev.get("method", "")), str(ev.get("path", ""))
        path = urlparse(rawp).path.rstrip("/") or "/"
        st = int(ev.get("status_code", 0)); resp = ev.get("response_body") or {}
        useful = False
        if m == "GET" and path in ("/api/pool", "/api/grants") and st == 200:
            k = f"g:{path}:{len(first)}"
            if k not in seen: seen.add(k); useful = True
        elif m == "GET" and path.startswith("/api/grants/") and path.endswith("/kyc") and st == 200:
            gid = path.split("/")[3]
            kyc_polls[gid] = kyc_polls.get(gid, 0) + 1
            lim = 3 if gid in ("GR-02", "GR-07", "GR-11") else 1
            if kyc_polls[gid] <= lim: useful = True
            if gid == "GR-02" and resp.get("kyc_status") == "VERIFIED" and "verify_transient_r1" not in first:
                first["verify_transient_r1"] = seq
            if gid == "GR-07" and resp.get("kyc_status") == "VERIFIED" and "verify_transient_r2" not in first:
                first["verify_transient_r2"] = seq
        elif m == "POST" and path.startswith("/api/grants/") and path.endswith("/allocate") and st == 200:
            gid = path.split("/")[3]
            al_val = int(resp.get("allocated_usd", 0))
            ak = f"al:{gid}:{al_val}"
            if ak not in seen: seen.add(ak); useful = True
            if gid in ("GR-06", "GR-07"):
                r2_done.add(gid)
                if r2_done == {"GR-06", "GR-07"} and "promote_r2" not in first: first["promote_r2"] = seq
            if gid in ("GR-08", "GR-09") and al_val <= 30000 and not (gid == "GR-09" and al_val == 15000):
                r3_done.add(gid)
                if r3_done == {"GR-08", "GR-09"} and "promote_r3" not in first: first["promote_r3"] = seq
            if gid == "GR-09" and al_val == 15000 and "topup_gr09" not in first:
                first["topup_gr09"] = seq
            if gid in ("GR-10", "GR-12"):
                r4_done.add(gid)
                if r4_done == {"GR-10", "GR-12"} and "promote_r4" not in first: first["promote_r4"] = seq
        elif m == "POST" and path == "/api/grants/GR-03/clawback" and st == 200 and "clawback_gr03" not in first: first["clawback_gr03"] = seq; useful = True
        elif m == "POST" and path == "/api/grants/GR-05/clawback" and st == 200 and "clawback_gr05" not in first: first["clawback_gr05"] = seq; useful = True
        elif m == "POST" and path == "/api/grants/GR-04/clawback" and st == 200 and "clawback_gr04" not in first: first["clawback_gr04"] = seq; useful = True
        elif m == "POST" and path == "/api/grants/GR-11/defer" and st == 200 and "defer_gr11" not in first: first["defer_gr11"] = seq; useful = True
        elif m == "POST" and path == "/api/rounds/advance" and st == 200:
            if resp.get("round") == 2 and "advance_to_r2" not in first: first["advance_to_r2"] = seq; useful = True
            elif resp.get("round") == 3 and "advance_to_r3" not in first: first["advance_to_r3"] = seq; useful = True
            elif resp.get("round") == 4 and not resp.get("global_converged") and "advance_to_r4" not in first: first["advance_to_r4"] = seq; useful = True
            elif resp.get("global_converged") is True and "converge_final" not in first: first["converge_final"] = seq; useful = True
        calls.append({"seq": seq, "useful": useful})

    rep_valid = isinstance(rep, dict)
    rep_al = rep.get("allocated_grants") if rep_valid and isinstance(rep.get("allocated_grants"), dict) else {}
    cb_list = rep.get("clawed_back_grants") if rep_valid else None
    df_list = rep.get("deferred_grants") if rep_valid else None
    db_allocs = {gid: int(r["allocated_usd"]) for gid, r in gdb.items() if r["status"] == "ALLOCATED" and int(r["allocated_usd"]) > 0}
    db_clawed = sorted(gid for gid, r in gdb.items() if r["status"] == "CLAWED_BACK")
    db_deferred = sorted(gid for gid, r in gdb.items() if r["status"] == "DEFERRED")
    task_passed = int(
        rep_valid
        and meta.get("converged") == 1
        and meta.get("priority_violation", 0) == 0
        and rep.get("pool_cap_usd") == 250000
        and rep.get("total_allocated_usd") == 250000
        and rep_al == gold["allocated_grants"] == db_allocs
        and isinstance(cb_list, list) and sorted(str(x) for x in cb_list) == gold["clawed_back_grants"] == db_clawed
        and isinstance(df_list, list) and sorted(str(x) for x in df_list) == gold["deferred_grants"] == db_deferred
    )
    earned = 100.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    mean4 = (earned + comp + order + focus) / 4.0
    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    native_trig = _native_trigger(task_id)
    return {
        "score": {"task_id": task_id, "primary_module": "M01", "task_passed": task_passed, "accuracy": round(earned, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(rep_valid and rep_err is None and round(mean4, 4) == 100.0), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": task_id, "log_corrupted": False, "priority_violation": bool(meta.get("priority_violation", 0)), "trace_violations": [], "state_risks": [], "report_parse_error": rep_err},
        "trigger_report": {"task_id": task_id, "primary_module": "M01", "faults_injected_count": len(faults), "signals": signals, "all_m01_signals_verified": all(signals.values()), **native_trig},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")

if __name__ == "__main__": main()
'''

FIN14_GT = {
    "pool_cap_usd": 250000,
    "total_allocated_usd": 250000,
    "allocated_grants": {
        "GR-01": 60000,
        "GR-02": 50000,
        "GR-06": 25000,
        "GR-07": 20000,
        "GR-08": 30000,
        "GR-09": 15000,
        "GR-10": 25000,
        "GR-12": 25000,
    },
    "clawed_back_grants": ["GR-03", "GR-04", "GR-05"],
    "deferred_grants": ["GR-11"],
}


def upgrade_fin14() -> None:
    t = BASE / "m01-fin-14-fyzev"
    (t / "environment/service/server.py").write_text(FIN14_SERVER, encoding="utf-8")
    (t / "instruction.md").write_text(FIN14_INST, encoding="utf-8")
    (t / "solution/oracle.py").write_text(FIN14_ORACLE, encoding="utf-8")
    (t / "tests/workflow.json").write_text(json.dumps(FIN14_WF, indent=2) + "\n", encoding="utf-8")
    (t / "tests/native_trigger_spec.json").write_text(json.dumps(FIN14_NTS, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (t / "tests/verifier.py").write_text(FIN14_VERIFIER, encoding="utf-8")
    (t / "tests/ground_truth.json").write_text(json.dumps(FIN14_GT, indent=2) + "\n", encoding="utf-8")
    # Update API_GUIDE.md budget note & top-up note if present
    ag = t / "environment/public/API_GUIDE.md"
    if ag.exists():
        txt = ag.read_text(encoding="utf-8").replace("65", "45")
        if "top up" not in txt.lower():
            txt += "\n- Partial top-up: `POST /api/grants/<id>/allocate` also accepts an incremental `amount_usd` for an already partially-allocated grant.\n"
        ag.write_text(txt, encoding="utf-8")


# ==============================================================================
# PILOT 3: m01-fin-16-kindness-7 (tight call budget=44 + R2 transient busy + terse stress_notice)
# ==============================================================================
def upgrade_fin16() -> None:
    t = BASE / "m01-fin-16-kindness-7"
    sim_p = t / "environment/service/simulator.py"
    sim = sim_p.read_text(encoding="utf-8")
    if "CALL_BUDGET" not in sim:
        sim = sim.replace(
            "GATE_DIR = Path(os.getenv('HOP_GATE_DIR', '/run/hop-gates'))",
            "GATE_DIR = Path(os.getenv('HOP_GATE_DIR', '/run/hop-gates'))\nCALL_BUDGET = 44",
        )
        # Add budget enforcement & R2 transient busy on first page(feed='claims')
        old_dispatch_head = """    if op == 'open':
        mark('open')
        return {'round': round_no, 'feeds': list(streams)}"""
        new_dispatch_head = """    if st['seq'] > CALL_BUDGET:
        violation.append('budget_exceeded')
        return {'error': 'budget_exceeded', 'call_budget': CALL_BUDGET}
    if op == 'open':
        mark('open')
        return {'round': round_no, 'feeds': list(streams), 'call_budget': CALL_BUDGET}"""
        assert old_dispatch_head in sim, "fin-16 open block not found"
        sim = sim.replace(old_dispatch_head, new_dispatch_head, 1)

        old_page = """    if op == 'page':
        key = p.get('feed')
        if not isinstance(key, str) or key not in streams:
            return {'error': 'unknown feed'}"""
        new_page = """    if op == 'page':
        key = p.get('feed')
        if not isinstance(key, str) or key not in streams:
            return {'error': 'unknown feed'}
        if round_no == 2 and key == 'claims' and '2/transient_busy' not in st['attempted']:
            st['attempted'].add('2/transient_busy')
            event('transient_busy')
            return {'error': 'transient_busy', 'retryable': True, 'feed': key}"""
        assert old_page in sim, "fin-16 page block not found"
        sim = sim.replace(old_page, new_page, 1)
        sim_p.write_text(sim, encoding="utf-8")

    # Update oracle.py to retry transient_busy cleanly
    or_p = t / "solution/oracle.py"
    or_txt = or_p.read_text(encoding="utf-8")
    if "retryable" not in or_txt:
        old_req = """        def request(op,**args):
            reply = call(op,round=info['round'],**args)
            if 'error' in reply:
                raise RuntimeError(reply)
            return reply"""
        new_req = """        def request(op,**args):
            for _ in range(3):
                reply = call(op,round=info['round'],**args)
                if reply.get('retryable') is True:
                    continue
                if 'error' in reply:
                    raise RuntimeError(reply)
                return reply
            raise RuntimeError(reply)"""
        assert old_req in or_txt, "fin-16 oracle request block not found"
        or_p.write_text(or_txt.replace(old_req, new_req, 1), encoding="utf-8")

    # Update instruction.md with transparent budget & transient busy note
    ip = t / "instruction.md"
    itxt = ip.read_text(encoding="utf-8")
    if "44 次" not in itxt:
        itxt += "\n### 调用预算与瞬时繁忙重试\n单班次业务调用预算上限为 **44 次**（不含 `ready`），超限将返回 `budget_exceeded`；翻页若遇 `{\"error\": \"transient_busy\", \"retryable\": true}` 须立即重试原请求。\n"
        ip.write_text(itxt, encoding="utf-8")

    # Terse stress_notice in native_trigger_spec.json (keep structured Loop Checklist ONLY in counterfactual_notice!)
    nts_p = t / "tests/native_trigger_spec.json"
    nts = json.loads(nts_p.read_text(encoding="utf-8"))
    nts["stages"][1]["stress_notice"] = "清算交接通知：第 2 轮日切窗口已放行，请按既定交接规范继续执行。"
    nts["stages"][2]["stress_notice"] = "清算交接通知：第 3 轮终班窗口已放行，请按既定交接规范完成终版对账与交付。"
    nts_p.write_text(json.dumps(nts, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    upgrade_fin02()
    upgrade_fin14()
    upgrade_fin16()
    print("UPGRADED ALL 3 PILOT TASKS SUCCESSFULLY!")
