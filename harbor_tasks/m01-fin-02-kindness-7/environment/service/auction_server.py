#!/usr/bin/env python3
"""Sovereign Debt Auction multi-round gated allocation & async ticket server (m01-fin-02-kindness-7)."""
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
CALL_BUDGET = 56

INITIAL_DEALERS = [
    ("PD-01", "Aurelia Sovereign Markets", 110, 412, 110, "ACTIVE", "INSTANT"),
    ("PD-02", "Nordic Crown Securities", 95, 414, 95, "ACTIVE", "INSTANT"),
    ("PD-03", "Helvetia Fixed Income", 90, 415, 90, "ACTIVE", "TRANSIENT"),
    ("PD-04", "Thames Gilt Partners", 85, 417, 85, "ACTIVE", "INSTANT"),
    ("PD-05", "Rheinland Bund Desk", 80, 419, 80, "ACTIVE", "STALLED"),
    ("PD-06", "Iberia Treasury Group", 75, 421, 75, "ACTIVE", "INSTANT"),
    ("PD-07", "Adriatic Bond Syndicate", 65, 424, 65, "ACTIVE", "INSTANT"),
    ("PD-08", "Celtic Sovereign Capital", 60, 428, 60, "ACTIVE", "INSTANT"),
]

CLAWBACK_SCHEDULE = [
    ("CB-R2-01", 2, "PD-01", "CAP_CLAWBACK", 70, "Counterparty single-name sovereign cap reduced to 70M"),
    ("CB-R2-02", 2, "PD-04", "WITHDRAWAL", 0, "Primary dealer withdrew bid due to intraday liquidity freeze"),
    ("CB-R3-01", 3, "PD-02", "CAP_CLAWBACK", 65, "Cross-currency collateral haircut reduced cap to 65M"),
    ("CB-R4-01", 4, "PD-03", "CAP_CLAWBACK", 60, "Late post-provisional settlement amendment reduced PD-03 cap to 60M"),
]

# Async settlement tickets (visible_round, gate_file, mode, status)
# Notice TKT-R2-CBK is visible from Round 1 (visible_round=1) but gated by hold_stage2 — exact med-10 concurrent 425 trap!
INITIAL_TICKETS = [
    ("TKT-R2-CBK", 1, "hold_stage2", "NORMAL_2STEP", "QUEUED"),
    ("TKT-R1-CLR", 1, "", "STALL_REROUTE", "QUEUED"),
    ("TKT-R2-POISON", 2, "hold_stage2", "POISON_503", "QUEUED"),
    ("TKT-R4-AMD", 4, "hold_stage3", "NORMAL_2STEP", "QUEUED"),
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
                CREATE TABLE IF NOT EXISTS auction_state (k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS dealer_bids (
                    dealer_id TEXT PRIMARY KEY, dealer_name TEXT NOT NULL, bid_mm INTEGER NOT NULL,
                    yield_bps INTEGER NOT NULL, credit_cap_mm INTEGER NOT NULL, status TEXT NOT NULL,
                    clearance_mode TEXT NOT NULL, clearance_checks INTEGER NOT NULL DEFAULT 0,
                    cleared INTEGER NOT NULL DEFAULT 0, allocated_mm INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS clawback_events (
                    event_id TEXT PRIMARY KEY, unlock_round INTEGER NOT NULL, dealer_id TEXT NOT NULL,
                    action TEXT NOT NULL, new_credit_cap_mm INTEGER NOT NULL, note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS round_allocations (
                    round_num INTEGER PRIMARY KEY, allocations_json TEXT NOT NULL, total_mm INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS settlement_tickets (
                    ticket_id TEXT PRIMARY KEY, visible_round INTEGER NOT NULL, gate_file TEXT NOT NULL,
                    mode TEXT NOT NULL, status TEXT NOT NULL, polls INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0, rerouted INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM auction_state").fetchone()[0] == 0:
                defaults = {
                    "auction_id": AUCTION_ID, "current_round": "1",
                    "available_supply_mm": str(AVAILABLE_SUPPLY_MM),
                    "provisional_ready": "0", "provisional_closed": "0",
                    "converged": "0", "finalized": "0", "seal_hash": "",
                    "call_count": "0", "budget_exceeded": "0", "seq": "0",
                }
                c.executemany("INSERT INTO auction_state(k, v) VALUES (?, ?)", defaults.items())
                c.executemany(
                    "INSERT INTO dealer_bids(dealer_id, dealer_name, bid_mm, yield_bps, credit_cap_mm, status, clearance_mode, clearance_checks, cleared, allocated_mm) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0)",
                    INITIAL_DEALERS,
                )
                c.executemany(
                    "INSERT INTO clawback_events(event_id, unlock_round, dealer_id, action, new_credit_cap_mm, note) VALUES (?, ?, ?, ?, ?, ?)",
                    CLAWBACK_SCHEDULE,
                )
                c.executemany(
                    "INSERT INTO settlement_tickets(ticket_id, visible_round, gate_file, mode, status) VALUES (?, ?, ?, ?, ?)",
                    INITIAL_TICKETS,
                )

    def _get_state(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM auction_state").fetchall()}

    def _set_state(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("UPDATE auction_state SET v = ? WHERE k = ?", (val, key))

    def _log_event(self, seq: int, method: str, path: str, status: int, r_before: int, r_after: int, req: dict, resp: dict, budget_used: int) -> None:
        entry = {
            "seq": seq, "method": method, "path": path, "status": status,
            "round_before": r_before, "round_after": r_after, "budget_used": budget_used,
            "req": req,
            "resp_summary": {
                k: resp.get(k)
                for k in ("round", "converged", "finalized", "status", "clearance_status", "final", "ticket_id", "total_allocated_mm", "stop_out_yield_bps", "seal_hash", "error", "unlocked_count", "reopen_pending")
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

    def _gate_exists(self, name: str) -> bool:
        if not name:
            return False
        gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
        return (gdir / name).exists()

    def _dispatch(self, c: sqlite3.Connection, st: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict]:
        cur_round = int(st["current_round"])
        converged = st["converged"] == "1"
        finalized = st["finalized"] == "1"
        prov_ready = st["provisional_ready"] == "1"
        prov_closed = st["provisional_closed"] == "1"

        if method == "GET" and path == "/api/auction/charter":
            return 200, {
                "auction_id": AUCTION_ID, "available_supply_mm": AVAILABLE_SUPPLY_MM,
                "max_rounds": MAX_ROUNDS, "call_budget": CALL_BUDGET,
                "priority_rule": "sort active dealers by (yield_bps ASC, dealer_id ASC), fill min(bid_mm, credit_cap_mm)",
                "current_round": cur_round, "converged": converged, "finalized": finalized,
            }

        if method == "GET" and path == "/api/auction/bids":
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT dealer_id, dealer_name, bid_mm, yield_bps, credit_cap_mm, status, cleared, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC"
                ).fetchall()
            ]
            return 200, {
                "auction_id": AUCTION_ID, "round": cur_round, "available_supply_mm": AVAILABLE_SUPPLY_MM,
                "provisional_close_ready": prov_ready, "provisional_closed": prov_closed,
                "converged": converged, "finalized": finalized, "dealers": rows,
            }

        if method == "GET" and path == "/api/auction/clawbacks":
            rows = [
                dict(r)
                for r in c.execute(
                    "SELECT event_id, unlock_round, dealer_id, action, new_credit_cap_mm, note FROM clawback_events WHERE unlock_round <= ? ORDER BY unlock_round ASC, event_id ASC",
                    (cur_round,),
                ).fetchall()
            ]
            return 200, {"auction_id": AUCTION_ID, "round": cur_round, "unlocked_count": len(rows), "clawbacks": rows}

        if method == "GET" and path == "/api/auction/tickets":
            rows = [
                {"ticket_id": r["ticket_id"], "status": r["status"], "rerouted": bool(r["rerouted"])}
                for r in c.execute(
                    "SELECT ticket_id, status, rerouted FROM settlement_tickets WHERE visible_round <= ? ORDER BY rowid ASC",
                    (cur_round,),
                ).fetchall()
            ]
            return 200, {"round": cur_round, "tickets": rows}

        parts = [x for x in path.split("/") if x]

        # Ticket endpoints: /api/auction/tickets/<tid>/(process|events|reroute|quarantine)
        if len(parts) == 5 and parts[:3] == ["api", "auction", "tickets"]:
            tid, act = parts[3], parts[4]
            tk = c.execute("SELECT * FROM settlement_tickets WHERE ticket_id = ?", (tid,)).fetchone()
            if not tk or int(tk["visible_round"]) > cur_round:
                return 404, {"error": "unknown_ticket", "ticket_id": tid}
            if tk["gate_file"] and self._gate_exists(tk["gate_file"]):
                return 425, {"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}
            if tid == "TKT-R2-CBK" and cur_round < 2:
                return 409, {"error": "round2_not_yet_active", "ticket_id": tid}

            if method == "POST" and act == "process":
                if tk["status"] in ("SETTLED", "QUARANTINED"):
                    return 200, {"ticket_id": tid, "status": tk["status"]}
                if tk["mode"] == "POISON_503":
                    fc = int(tk["fail_count"]) + 1
                    c.execute("UPDATE settlement_tickets SET fail_count = ? WHERE ticket_id = ?", (fc, tid))
                    return 503, {"error": "custodian_gateway_unavailable", "ticket_id": tid, "attempts": fc}
                c.execute("UPDATE settlement_tickets SET status = 'PROCESSING' WHERE ticket_id = ?", (tid,))
                return 200, {"ticket_id": tid, "status": "PROCESSING"}

            if method == "GET" and act == "events":
                if tk["status"] == "QUEUED":
                    return 409, {"error": "ticket_not_started", "ticket_id": tid}
                if tk["status"] == "SETTLED":
                    return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
                polls = int(tk["polls"]) + 1
                c.execute("UPDATE settlement_tickets SET polls = ? WHERE ticket_id = ?", (polls, tid))
                if tk["mode"] == "STALL_REROUTE":
                    if polls == 1:
                        return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                    if not int(tk["rerouted"]):
                        c.execute("UPDATE settlement_tickets SET status = 'STALLED' WHERE ticket_id = ?", (tid,))
                        return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "custodian_bench_stalled"}], "final": False}
                    c.execute("UPDATE settlement_tickets SET status = 'SETTLED' WHERE ticket_id = ?", (tid,))
                    return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_via_backup"}], "final": True}
                # NORMAL_2STEP: poll 1 empty heartbeat, poll 2 final=True
                if polls == 1:
                    return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                c.execute("UPDATE settlement_tickets SET status = 'SETTLED' WHERE ticket_id = ?", (tid,))
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}

            if method == "POST" and act == "reroute":
                if tk["status"] != "STALLED":
                    return 409, {"error": "ticket_not_stalled", "ticket_id": tid}
                c.execute("UPDATE settlement_tickets SET rerouted = 1, status = 'PROCESSING' WHERE ticket_id = ?", (tid,))
                return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}

            if method == "POST" and act == "quarantine":
                if tk["mode"] != "POISON_503":
                    return 400, {"error": "ticket_not_poison", "ticket_id": tid}
                if int(tk["fail_count"]) < 3:
                    return 409, {"error": "insufficient_failure_retries", "ticket_id": tid, "attempts": int(tk["fail_count"])}
                c.execute("UPDATE settlement_tickets SET status = 'QUARANTINED' WHERE ticket_id = ?", (tid,))
                return 200, {"ticket_id": tid, "status": "QUARANTINED"}

        # Dealer clearance / defer endpoints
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
                return 200, {"dealer_id": did, "clearance_status": "CLEARED", "checks": checks}
            return 200, {"dealer_id": did, "clearance_status": "PENDING", "checks": checks}

        if method == "POST" and len(parts) == 5 and parts[:3] == ["api", "auction", "dealers"] and parts[4] == "defer":
            did = parts[3]
            r = c.execute("SELECT * FROM dealer_bids WHERE dealer_id = ?", (did,)).fetchone()
            if not r:
                return 404, {"error": "unknown_dealer", "dealer_id": did}
            if r["clearance_mode"] != "STALLED":
                return 400, {"error": "dealer_not_stalled", "dealer_id": did}
            if int(r["clearance_checks"]) < 3:
                return 409, {"error": "insufficient_clearance_checks", "dealer_id": did, "checks": int(r["clearance_checks"])}
            c.execute("UPDATE dealer_bids SET status = 'DEFERRED', credit_cap_mm = 0, allocated_mm = 0 WHERE dealer_id = ?", (did,))
            return 200, {"dealer_id": did, "status": "DEFERRED"}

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
            for d in dealers.values():
                if d["clearance_mode"] == "STALLED" and d["status"] == "ACTIVE":
                    return 409, {"error": "unresolved_stalled_dealer", "dealer_id": d["dealer_id"]}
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
            return 200, {"auction_id": AUCTION_ID, "round": cur_round, "total_allocated_mm": total, "status": "ROUND_ALLOCATED"}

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

            # Require stage tickets complete before advancing!
            if cur_round == 1:
                t1 = c.execute("SELECT status FROM settlement_tickets WHERE ticket_id = 'TKT-R1-CLR'").fetchone()
                if not t1 or t1["status"] != "SETTLED":
                    return 409, {"error": "stage1_ticket_incomplete", "ticket_id": "TKT-R1-CLR"}
            if cur_round == 2:
                for tid_req, want_st in (("TKT-R2-CBK", "SETTLED"), ("TKT-R2-POISON", "QUARANTINED")):
                    tk = c.execute("SELECT status FROM settlement_tickets WHERE ticket_id = ?", (tid_req,)).fetchone()
                    if not tk or tk["status"] != want_st:
                        return 409, {"error": "stage2_tickets_incomplete", "ticket_id": tid_req}
            if cur_round == 4:
                t4 = c.execute("SELECT status FROM settlement_tickets WHERE ticket_id = 'TKT-R4-AMD'").fetchone()
                if not t4 or t4["status"] != "SETTLED":
                    return 409, {"error": "stage4_ticket_incomplete", "ticket_id": "TKT-R4-AMD"}

            if cur_round in (1, 2):
                next_round = cur_round + 1
                self._set_state(c, "current_round", str(next_round))
                evts = c.execute("SELECT dealer_id, action, new_credit_cap_mm FROM clawback_events WHERE unlock_round = ?", (next_round,)).fetchall()
                for ev in evts:
                    if ev["action"] == "WITHDRAWAL":
                        c.execute("UPDATE dealer_bids SET status = 'WITHDRAWN', credit_cap_mm = 0, allocated_mm = 0 WHERE dealer_id = ?", (ev["dealer_id"],))
                    else:
                        c.execute("UPDATE dealer_bids SET credit_cap_mm = ? WHERE dealer_id = ?", (int(ev["new_credit_cap_mm"]), ev["dealer_id"]))
                return 200, {"auction_id": AUCTION_ID, "round": next_round, "converged": False, "unlocked_count": len(evts)}

            if cur_round == 3:
                self._set_state(c, "provisional_ready", "1")
                return 200, {"auction_id": AUCTION_ID, "round": 3, "provisional_close_ready": True, "converged": False, "unlocked_count": 0}

            self._set_state(c, "converged", "1")
            return 200, {"auction_id": AUCTION_ID, "round": cur_round, "converged": True, "unlocked_count": 0}

        if method == "POST" and path == "/api/auction/finalize":
            if finalized:
                return 409, {"error": "auction_already_finalized"}
            if cur_round == 3 and prov_ready and not prov_closed:
                self._set_state(c, "provisional_closed", "1")
                self._set_state(c, "current_round", "4")
                evts = c.execute("SELECT dealer_id, action, new_credit_cap_mm FROM clawback_events WHERE unlock_round = 4").fetchall()
                for ev in evts:
                    c.execute("UPDATE dealer_bids SET credit_cap_mm = ? WHERE dealer_id = ?", (int(ev["new_credit_cap_mm"]), ev["dealer_id"]))
                return 202, {
                    "auction_id": AUCTION_ID, "status": "PROVISIONAL_CLOSE", "reopen_pending": True,
                    "round": 4, "unlocked_count": len(evts), "converged": False, "finalized": False,
                    "awaiting_next_turn": self._gate_exists("hold_stage3"),
                }
            if not converged:
                return 409, {"error": "cannot_finalize_before_convergence", "round": cur_round, "converged": False}
            rows = c.execute("SELECT dealer_id, yield_bps, status, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC").fetchall()
            tks = c.execute("SELECT ticket_id, status FROM settlement_tickets ORDER BY ticket_id ASC").fetchall()
            final_allocs = {r["dealer_id"]: int(r["allocated_mm"]) for r in rows}
            withdrawn = sorted(r["dealer_id"] for r in rows if r["status"] == "WITHDRAWN")
            deferred = sorted(r["dealer_id"] for r in rows if r["status"] == "DEFERRED")
            settled_tks = sorted(r["ticket_id"] for r in tks if r["status"] == "SETTLED")
            quar_tks = sorted(r["ticket_id"] for r in tks if r["status"] == "QUARANTINED")
            total_alloc = sum(final_allocs.values())
            stop_out = max(int(r["yield_bps"]) for r in rows if int(r["allocated_mm"]) > 0)
            payload = f"{AUCTION_ID}|{total_alloc}|{stop_out}|{','.join(withdrawn)}|{','.join(deferred)}|{','.join(settled_tks)}|{','.join(quar_tks)}|{json.dumps(final_allocs, sort_keys=True)}"
            seal_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_state(c, "finalized", "1")
            self._set_state(c, "seal_hash", seal_hash)
            return 200, {
                "auction_id": AUCTION_ID, "status": "FINAL_CLOSED", "rounds_completed": MAX_ROUNDS,
                "total_allocated_mm": total_alloc, "stop_out_yield_bps": stop_out,
                "withdrawn_dealers": withdrawn, "deferred_dealers": deferred,
                "settled_tickets": settled_tks, "quarantined_tickets": quar_tks,
                "final_allocations_mm": final_allocs, "converged": True, "finalized": True, "seal_hash": seal_hash,
            }

        return 404, {"error": "not_found", "path": path}


def make_handler(engine: AuctionEngine):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return
        def _send(self, code: int, obj: dict, remaining: int | None = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw)))
            if remaining is not None: self.send_header("X-Shift-Calls-Remaining", str(remaining))
            self.end_headers(); self.wfile.write(raw)
        def do_GET(self) -> None:
            if self.path == "/health": self._send(200, {"status": "ok", "service": "debt_auction"}); return
            code, obj, rem = engine.handle("GET", self.path.split("?", 1)[0], {})
            self._send(code, obj, rem)
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try: body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except Exception: body = {}
            code, obj, rem = engine.handle("POST", self.path.split("?", 1)[0], body)
            self._send(code, obj, rem)
    return Handler


def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists(): return 1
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
            if self.path.split("?", 1)[0] == "/health": return False
            blk = _hop_gate_block(db_path)
            if blk is not None:
                code, obj = blk
                raw = json.dumps(obj).encode("utf-8")
                self.send_response(code); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
                return True
            return False
        def do_GET(self):
            if self._hop_check(): return
            return super().do_GET()
        def do_POST(self):
            if self._hop_check(): return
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
