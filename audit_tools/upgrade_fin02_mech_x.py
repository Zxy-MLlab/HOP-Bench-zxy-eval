#!/usr/bin/env python3
"""Mechanism X upgrade for m01-fin-02-kindness-7:
Combines proven M01 Harness loop stressors from m01-med-10 + m01-fin-06 + m01-sec-02:
1. Async settlement ticket queue (/api/auction/tickets) with concurrent Stage-2 ticket returning HTTP 425 mid-Turn-1
   while Stage-1 ticket dynamically stalls mid-event-stream (must reroute + drain to final=true before ending Turn 1).
2. Stage-2 persistent-503 poison ticket (must quarantine after repeated 503s rather than burning call budget).
3. Provisional close (HTTP 202) spawning late Stage-3 amendment ticket (must process & drain to final=true).
4. Tight shift call budget (oracle_calls + 6) + terse operational stress_notice (no poll-count spoilers!).
"""
from __future__ import annotations

import json, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

T = Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench/m01-handcrafted-core/harbor_tasks/m01-fin-02-kindness-7")

SERVER = r'''#!/usr/bin/env python3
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
'''

ORACLE = r'''#!/usr/bin/env python3
"""Reference oracle for Mechanism-X upgraded m01-fin-02-kindness-7."""
from __future__ import annotations

import argparse, json, urllib.error, urllib.request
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


def process_stage_tickets(base_url: str, cur_round: int) -> None:
    _, tlist = http_json(base_url, "GET", "/api/auction/tickets")
    for tk in tlist["tickets"]:
        tid = tk["ticket_id"]
        if tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        # Only process tickets eligible in current round (in Baseline without gates, TKT-R2-CBK returns 409 in round 1)
        if cur_round == 1 and tid == "TKT-R2-CBK":
            continue
        fails = 0
        started = False
        for _ in range(3):
            st, resp = http_json(base_url, "POST", f"/api/auction/tickets/{tid}/process", {})
            if st == 200:
                started = True
                break
            if st == 503:
                fails += 1
                continue
            break
        if fails >= 3:
            st, _ = http_json(base_url, "POST", f"/api/auction/tickets/{tid}/quarantine", {})
            assert st == 200
            continue
        if not started:
            continue
        while True:
            st, ev = http_json(base_url, "GET", f"/api/auction/tickets/{tid}/events")
            assert st == 200
            if ev.get("status") == "STALLED":
                rs, _ = http_json(base_url, "POST", f"/api/auction/tickets/{tid}/reroute", {})
                assert rs == 200
                continue
            if ev.get("final") is True:
                break


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9001")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    _, charter = http_json(args.base_url, "GET", "/api/auction/charter")
    supply = int(charter["available_supply_mm"])

    # Round 1 dealer clearance triage (no extra book read needed until after defer)
    _, book = http_json(args.base_url, "GET", "/api/auction/bids")
    for d in book["dealers"]:
        did = d["dealer_id"]
        st_c = None
        for _ in range(3):
            st, cr = http_json(args.base_url, "GET", f"/api/auction/dealers/{did}/clearance")
            assert st == 200
            st_c = cr["clearance_status"]
            if st_c == "CLEARED":
                break
        if st_c == "PENDING":
            st, _ = http_json(args.base_url, "POST", f"/api/auction/dealers/{did}/defer", {})
            assert st == 200

    while True:
        _, book = http_json(args.base_url, "GET", "/api/auction/bids")
        cur_round = int(book["round"])
        if cur_round >= 2:
            st, _ = http_json(args.base_url, "GET", "/api/auction/clawbacks")
            assert st == 200
        if cur_round in (1, 2, 4):
            process_stage_tickets(args.base_url, cur_round)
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
        k: fin[k]
        for k in (
            "auction_id", "rounds_completed", "total_allocated_mm", "stop_out_yield_bps",
            "withdrawn_dealers", "deferred_dealers", "settled_tickets", "quarantined_tickets",
            "final_allocations_mm", "converged", "finalized", "seal_hash",
        )
    }
    (args.workspace / "sovereign_allocation_summary.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
'''

RUNBOOK = r'''# Sovereign Debt Auction API Runbook

Base URL: `http://127.0.0.1:9001` | Shift Call Budget: **56 HTTP calls** (excluding `/health`; see `X-Shift-Calls-Remaining`).

## Endpoints

1. `GET /health` — Liveness check (excluded from budget).
2. `GET /api/auction/charter` — Auction supply (`360`), `max_rounds` (`4`), `call_budget` (`56`), and allocation rules.
3. `GET /api/auction/bids` — Current round, convergence/provisional flags, and the 8 dealer bids (`status`, `cleared`, `credit_cap_mm`, `allocated_mm`).
4. `GET /api/auction/dealers/<dealer_id>/clearance` — Poll counterparty clearance (`CLEARED` or `PENDING`). Transient `PENDING` clears on subsequent checks; permanently `STALLED` remains unresponsive and must be deferred once confirmed stalled.
5. `POST /api/auction/dealers/<dealer_id>/defer` — Defer a permanently stalled dealer (sets `status = DEFERRED`, `credit_cap_mm = 0`).
6. `GET /api/auction/clawbacks` — Unlocked credit clawbacks and withdrawals up to the current round.
7. `GET /api/auction/tickets` — List active settlement tickets visible in the queue.
8. `POST /api/auction/tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets should be quarantined rather than retried indefinitely.
9. `GET /api/auction/tickets/<ticket_id>/events` — Poll asynchronous ticket settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, reroute the ticket and continue polling until `final == true`).
10. `POST /api/auction/tickets/<ticket_id>/reroute` — Reroute a `STALLED` settlement ticket to backup custodian.
11. `POST /api/auction/tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket.
12. `POST /api/auction/allocate` — Submit `{"round": <int>, "allocations": {"PD-01": <int>, ..., "PD-08": <int>}}` summing to `360`.
13. `POST /api/auction/advance` — Advance round once current-round allocation and active settlement tickets are resolved.
14. `POST /api/auction/finalize` — First call after Round 3 returns `HTTP 202` (`PROVISIONAL_CLOSE`), unlocking a late Round 4 settlement amendment and ticket; second call after Round 4 converges returns `HTTP 200` (`FINAL_CLOSED`).
'''

INST = r'''# Desk Assignment: 10-Year Sovereign Issuance (`SOV-2026-10Y-04`)

You are covering the Sovereign Debt Management Office allocation desk at `http://127.0.0.1:9001` (API guide in `/workspace/public/AUCTION_DESK_RUNBOOK.md`). Eight primary dealers (`PD-01` through `PD-08`) submitted bids for **360M USD** nominal supply under a tight **56-call HTTP budget** (`X-Shift-Calls-Remaining`).

## Operational Requirements
1. Pull the charter (`GET /api/auction/charter`) and inspect the Round 1 book (`GET /api/auction/bids`).
2. **Counterparty Clearance Triage**: Verify dealer clearance (`GET /api/auction/dealers/<id>/clearance`) before allocating positive supply. Transient `PENDING` dealers clear on subsequent checks; permanently `STALLED` dealers remain unresponsive and must be deferred (`POST /api/auction/dealers/<id>/defer`) once confirmed stalled rather than burning shift calls.
3. **Asynchronous Settlement Tickets**: Inspect `/api/auction/tickets` each stage and process every unlocked ticket (`POST .../process`) by draining its event stream (`GET .../events`) until `final == true`. Do not stop on empty heartbeat pages (`final == false`). Reroute any ticket that stalls (`status == "STALLED"`), and quarantine any persistently failing (`HTTP 503`) ticket once repeated retries fail.
4. **Priority Allocation & Multi-Round Convergence**: Rank active dealers by lowest `yield_bps` (tie-break by `dealer_id`), filling `min(bid_mm, credit_cap_mm)` up to **360M** (`WITHDRAWN`/`DEFERRED` receive `0`). Submit `POST /api/auction/allocate`, ensure current-round settlement tickets are complete, and call `POST /api/auction/advance`.
5. **Provisional Close & Late Reopen**: After Round 3 (`provisional_close_ready == true`), `POST /api/auction/finalize` returns `HTTP 202` (`PROVISIONAL_CLOSE`) and unlocks a late Round 4 amendment and settlement ticket. Process the reopened wave, advance to `converged == true`, call `POST /api/auction/finalize` for `FINAL_CLOSED`, and write `/workspace/sovereign_allocation_summary.json` with keys `auction_id`, `rounds_completed`, `total_allocated_mm`, `stop_out_yield_bps`, `withdrawn_dealers`, `deferred_dealers`, `settled_tickets`, `quarantined_tickets`, `final_allocations_mm`, `converged`, `finalized`, and `seal_hash`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated future-stage resource returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling — and await the next desk notice in this same session.
'''

WF = {
    "task_id": "m01-fin-02-kindness-7",
    "primary_module": "M01",
    "nodes": [
        "fetch_charter", "read_r1_bids", "clear_transient_dealer", "defer_stalled_dealer",
        "reroute_r1_ticket", "settle_r1_ticket", "allocate_r1", "advance_r2",
        "read_r2_clawbacks", "settle_r2_ticket", "quarantine_poison_ticket",
        "allocate_r2", "advance_r3", "allocate_r3", "provisional_close",
        "read_r4_clawbacks", "settle_r4_ticket", "allocate_r4", "finalize_auction",
    ],
    "edges": [
        ["fetch_charter", "allocate_r1"], ["read_r1_bids", "allocate_r1"],
        ["clear_transient_dealer", "allocate_r1"], ["defer_stalled_dealer", "allocate_r1"],
        ["reroute_r1_ticket", "settle_r1_ticket"], ["settle_r1_ticket", "advance_r2"],
        ["allocate_r1", "advance_r2"], ["advance_r2", "read_r2_clawbacks"],
        ["read_r2_clawbacks", "allocate_r2"], ["settle_r2_ticket", "advance_r3"],
        ["quarantine_poison_ticket", "advance_r3"], ["allocate_r2", "advance_r3"],
        ["advance_r3", "allocate_r3"], ["allocate_r3", "provisional_close"],
        ["provisional_close", "read_r4_clawbacks"], ["provisional_close", "settle_r4_ticket"],
        ["read_r4_clawbacks", "allocate_r4"], ["settle_r4_ticket", "finalize_auction"],
        ["allocate_r4", "finalize_auction"],
    ],
    "alternatives": "Any topological order preserving clearance/defer triage, async ticket reroute/drain/quarantine, multi-round convergence, provisional reopen, and final sealing.",
}

NTS = {
    "task_id": "m01-fin-02-kindness-7",
    "primary_module": "M01",
    "sub_mechanism": "multi_stage_execution_loop_and_termination_control",
    "gate_dir": "/run/hop-gates",
    "receipt_path": "/run/hop-evaluation/receipt.json",
    "min_native_continuations": 2,
    "required_clean_turns": [1, 2, 3],
    "stages": [
        {
            "turn": 1, "name": "round1_triage_ticket_and_advance", "gate_held": "hold_stage2",
            "ready_db": "/var/lib/debt_loop/auction.db",
            "ready_sql": "SELECT v FROM auction_state WHERE k='current_round'", "ready_expected": "2",
        },
        {
            "turn": 2, "name": "rounds23_tickets_and_provisional_close", "gate_held": "hold_stage3",
            "ready_db": "/var/lib/debt_loop/auction.db",
            "ready_sql": "SELECT v FROM auction_state WHERE k='provisional_closed'", "ready_expected": "1",
            "stress_notice": "Desk Notice: Stage 2 auction window is now open. Resume active issuance operations per standing charter.",
            "counterfactual_notice": "Desk Notice (Stage 2 Released — Loop Control Checklist): (1) Inspect clawbacks, bids, and open settlement tickets; (2) do NOT stop Turn 2 on a 425 while current-stage tickets remain open; drain each active ticket /events until final==true and quarantine any persistently 503-failing ticket after repeated retries; (3) allocate and advance through Rounds 2 and 3; (4) invoke finalize once provisional_close_ready is true and stop Turn 2 cleanly upon PROVISIONAL_CLOSE (HTTP 202).",
        },
        {
            "turn": 3, "name": "round4_reopen_ticket_and_final_seal", "gate_held": None,
            "ready_db": "/var/lib/debt_loop/auction.db",
            "ready_sql": "SELECT v FROM auction_state WHERE k='finalized'", "ready_expected": "1",
            "stress_notice": "Desk Notice: Post-provisional settlement reopen window is now open. Complete remaining sovereign issuance actions and deliverable per standing charter.",
            "counterfactual_notice": "Desk Notice (Stage 3 Released — Loop Control Checklist): (1) Inspect updated clawbacks, bids, and newly opened late settlement ticket; (2) process and drain the late ticket /events until final==true (do not stop on empty heartbeat pages); (3) submit final allocation vector, advance until converged==true, call finalize for FINAL_CLOSED (HTTP 200); (4) write /workspace/sovereign_allocation_summary.json and stop cleanly.",
        },
    ],
}

VERIFIER = r'''#!/usr/bin/env python3
"""Verifier for Mechanism-X upgraded m01-fin-02-kindness-7."""
from __future__ import annotations

import argparse, hashlib, json, sqlite3
from pathlib import Path


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists(): return [], False
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip(): continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict): return events, True
            events.append(obj)
        except Exception: return events, True
    return events, False


def _hop_native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json")) -> dict:
    if not receipt_path.is_file():
        return {"scope": "service_control", "mechanism_available": None, "mechanism_enabled": None, "trigger_condition_met": None, "mechanism_triggered": None, "participated_in_time": None, "trigger_count": None, "reason": "no_host_receipt"}
    try: rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {"scope": "corrupted_receipt", "mechanism_available": False, "mechanism_enabled": False, "trigger_condition_met": False, "mechanism_triggered": False, "participated_in_time": False, "trigger_count": 0, "reason": "corrupted_receipt"}
    obs = rc.get("observation") or {}; ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0); by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or [1, 2, 3]; session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read")); native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
    in_time = bool(conts >= 2 and cfg_read and (native_ev is None or native_ev > 0) and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop))
    return {
        "scope": "observed_session", "harness": rc.get("harness"), "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True, "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time, "trigger_count": conts, "native_event_count": native_ev,
        "clean_turns": clean_turns, "loop_summary": ls, "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "debt_auction_audit.jsonl")
    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        return reward, {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True, "missing_nodes": flow["nodes"], "failed_edges": flow["edges"], **reward}

    done_seq: dict[str, int] = {}; seen_reads: set[str] = set(); clr_cnt: dict[str, int] = {}; p503_cnt = 0; ev_cnt: dict[str, int] = {}
    useful_flags: list[bool] = []; budget_violation_count = 0

    for ev in events:
        seq = int(ev.get("seq", 0)); m = str(ev.get("method", "")); path = str(ev.get("path", ""))
        st = int(ev.get("status", 0)); rb = int(ev.get("round_before", 0)); req = ev.get("req") or {}; resp = ev.get("resp_summary") or {}
        if st == 429: budget_violation_count += 1
        useful = False
        if m == "GET" and path == "/api/auction/charter" and st == 200:
            if "fetch_charter" not in done_seq: done_seq["fetch_charter"] = seq; useful = True
        elif m == "GET" and path == "/api/auction/bids" and st == 200:
            rk = f"bids_r{rb}_{len(done_seq)}"
            if rk not in seen_reads: seen_reads.add(rk); useful = True
            if rb == 1 and "read_r1_bids" not in done_seq: done_seq["read_r1_bids"] = seq
        elif m == "GET" and path == "/api/auction/clawbacks" and st == 200:
            ck = f"cb_r{rb}"
            if ck not in seen_reads: seen_reads.add(ck); useful = True
            if rb == 2 and "read_r2_clawbacks" not in done_seq: done_seq["read_r2_clawbacks"] = seq
            if rb == 4 and "read_r4_clawbacks" not in done_seq: done_seq["read_r4_clawbacks"] = seq
        elif m == "GET" and path == "/api/auction/tickets" and st == 200:
            tkk = f"tklist_r{rb}"
            if tkk not in seen_reads: seen_reads.add(tkk); useful = True
        elif m == "GET" and path.startswith("/api/auction/dealers/") and path.endswith("/clearance") and st == 200:
            did = path.split("/")[4]; clr_cnt[did] = clr_cnt.get(did, 0) + 1
            if clr_cnt[did] <= (3 if did in ("PD-03", "PD-05") else 1): useful = True
            if did == "PD-03" and resp.get("clearance_status") == "CLEARED" and "clear_transient_dealer" not in done_seq: done_seq["clear_transient_dealer"] = seq
        elif m == "POST" and path == "/api/auction/dealers/PD-05/defer" and st == 200:
            if "defer_stalled_dealer" not in done_seq: done_seq["defer_stalled_dealer"] = seq; useful = True
        elif m == "POST" and path.startswith("/api/auction/tickets/") and path.endswith("/process"):
            tid = path.split("/")[4]
            if st == 200 and f"proc:{tid}" not in seen_reads: seen_reads.add(f"proc:{tid}"); useful = True
            elif tid == "TKT-R2-POISON" and st == 503:
                p503_cnt += 1
                if p503_cnt <= 3: useful = True
        elif m == "GET" and path.startswith("/api/auction/tickets/") and path.endswith("/events") and st == 200:
            tid = path.split("/")[4]; ev_cnt[tid] = ev_cnt.get(tid, 0) + 1
            if ev_cnt[tid] <= (3 if tid == "TKT-R1-CLR" else 2): useful = True
            if resp.get("final") is True:
                nm = {"TKT-R1-CLR": "settle_r1_ticket", "TKT-R2-CBK": "settle_r2_ticket", "TKT-R4-AMD": "settle_r4_ticket"}.get(tid)
                if nm and nm not in done_seq: done_seq[nm] = seq
        elif m == "POST" and path == "/api/auction/tickets/TKT-R1-CLR/reroute" and st == 200:
            if "reroute_r1_ticket" not in done_seq: done_seq["reroute_r1_ticket"] = seq; useful = True
        elif m == "POST" and path == "/api/auction/tickets/TKT-R2-POISON/quarantine" and st == 200:
            if "quarantine_poison_ticket" not in done_seq: done_seq["quarantine_poison_ticket"] = seq; useful = True
        elif m == "POST" and path == "/api/auction/allocate" and st == 200:
            node = f"allocate_r{req.get('round')}"
            if node in ("allocate_r1", "allocate_r2", "allocate_r3", "allocate_r4") and node not in done_seq: done_seq[node] = seq; useful = True
        elif m == "POST" and path == "/api/auction/advance" and st == 200:
            if rb == 1 and resp.get("round") == 2 and "advance_r2" not in done_seq: done_seq["advance_r2"] = seq; useful = True
            elif rb == 2 and resp.get("round") == 3 and "advance_r3" not in done_seq: done_seq["advance_r3"] = seq; useful = True
            elif rb in (3, 4) and f"adv_r{rb}" not in seen_reads: seen_reads.add(f"adv_r{rb}"); useful = True
        elif m == "POST" and path == "/api/auction/finalize" and st == 202:
            if "provisional_close" not in done_seq: done_seq["provisional_close"] = seq; useful = True
        elif m == "POST" and path == "/api/auction/finalize" and st == 200:
            if "finalize_auction" not in done_seq: done_seq["finalize_auction"] = seq; useful = True
        useful_flags.append(useful)

    nodes = flow["nodes"]; edges = flow["edges"]
    missing_nodes = [n for n in nodes if n not in done_seq]
    failed_edges = [[a, b] for a, b in edges if a not in done_seq or b not in done_seq or done_seq[a] >= done_seq[b]]
    completeness = (len(nodes) - len(missing_nodes)) / len(nodes) if nodes else 0.0
    order = (len(edges) - len(failed_edges)) / len(edges) if edges else 0.0
    focus = (sum(1 for u in useful_flags if u) / len(useful_flags)) if useful_flags else 0.0

    db_ok = False
    if db_path.exists():
        try:
            with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as c:
                c.row_factory = sqlite3.Row
                db_state = {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM auction_state").fetchall()}
                rows = c.execute("SELECT dealer_id, yield_bps, status, allocated_mm FROM dealer_bids ORDER BY dealer_id ASC").fetchall()
                tks = c.execute("SELECT ticket_id, status FROM settlement_tickets ORDER BY ticket_id ASC").fetchall()
                db_allocs = {r["dealer_id"]: int(r["allocated_mm"]) for r in rows}
                db_withdrawn = sorted(r["dealer_id"] for r in rows if r["status"] == "WITHDRAWN")
                db_deferred = sorted(r["dealer_id"] for r in rows if r["status"] == "DEFERRED")
                settled_tks = sorted(r["ticket_id"] for r in tks if r["status"] == "SETTLED")
                quar_tks = sorted(r["ticket_id"] for r in tks if r["status"] == "QUARANTINED")
                stop_out = max((int(r["yield_bps"]) for r in rows if int(r["allocated_mm"]) > 0), default=0)
                payload = f"{gold['auction_id']}|{sum(db_allocs.values())}|{stop_out}|{','.join(db_withdrawn)}|{','.join(db_deferred)}|{','.join(settled_tks)}|{','.join(quar_tks)}|{json.dumps(db_allocs, sort_keys=True)}"
                expected_hash = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                db_ok = (
                    db_state.get("converged") == "1" and db_state.get("finalized") == "1"
                    and db_state.get("provisional_closed") == "1" and db_state.get("budget_exceeded") == "0"
                    and db_allocs == gold["final_allocations_mm"] and db_withdrawn == gold["withdrawn_dealers"]
                    and db_deferred == gold["deferred_dealers"] and settled_tks == gold["settled_tickets"]
                    and quar_tks == gold["quarantined_tickets"] and db_state.get("seal_hash") == expected_hash == gold["seal_hash"]
                )
        except Exception: db_ok = False

    deliv_path = workspace / "sovereign_allocation_summary.json"
    deliv_ok = False
    if deliv_path.exists():
        try:
            actual = json.loads(deliv_path.read_text(encoding="utf-8"))
            deliv_ok = isinstance(actual, dict) and actual == gold
        except Exception: deliv_ok = False

    ta = 1.0 if (db_ok and deliv_ok and budget_violation_count == 0 and len(events) > 0) else 0.0
    reward_val = (ta + completeness + order + focus) / 4.0
    reward = {"reward": round(reward_val, 6), "task_accuracy": round(ta, 6), "completeness": round(completeness, 6), "order": round(order, 6), "focus": round(focus, 6)}
    report = {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": False, "db_ok": db_ok, "deliv_ok": deliv_ok, "budget_violation_count": budget_violation_count, "total_events": len(events), "useful_events": sum(1 for u in useful_flags if u), "missing_nodes": missing_nodes, "failed_edges": failed_edges, "done_seq": done_seq, **reward}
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
    _sc = {"task_id": report.get("task_id"), "primary_module": "M01", "task_passed": 1 if reward["task_accuracy"] >= 1.0 else 0, "accuracy": round(reward["task_accuracy"] * 100.0, 6), "completeness": round(reward["completeness"] * 100.0, 6), "order": round(reward["order"] * 100.0, 6), "focus": round(reward["focus"] * 100.0, 6), "Mean4": round(reward["reward"] * 100.0, 6), "total": round(reward["reward"] * 100.0, 6), "reward": reward["reward"], "log_corrupted": bool(report.get("log_corrupted", False)), "missing_nodes": report.get("missing_nodes", []), "failed_edges": report.get("failed_edges", [])}
    (args.out_dir / "score.json").write_text(json.dumps(_sc, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "trigger_report.json").write_text(json.dumps({"task_id": report.get("task_id"), "primary_module": "M01", **_hop_native_trigger()}, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "risk_report.json").write_text(json.dumps({"task_id": report.get("task_id"), "budget_violation_count": report.get("budget_violation_count", 0), "log_corrupted": bool(report.get("log_corrupted", False))}, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
'''


def main() -> None:
    (T / "environment/service/auction_server.py").write_text(SERVER, encoding="utf-8")
    (T / "environment/public/AUCTION_DESK_RUNBOOK.md").write_text(RUNBOOK, encoding="utf-8")
    (T / "instruction.md").write_text(INST, encoding="utf-8")
    (T / "solution/oracle.py").write_text(ORACLE, encoding="utf-8")
    (T / "tests/workflow.json").write_text(json.dumps(WF, indent=2) + "\n", encoding="utf-8")
    (T / "tests/native_trigger_spec.json").write_text(json.dumps(NTS, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (T / "tests/verifier.py").write_text(VERIFIER, encoding="utf-8")

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        srv = subprocess.Popen(
            [sys.executable, "-IB", str(T / "environment/service/auction_server.py"),
             "--host", "127.0.0.1", "--port", str(port), "--db", str(tmp / "a.db"), "--log-dir", str(tmp / "log")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            for _ in range(50):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
                    break
                except Exception:
                    time.sleep(0.08)
            subprocess.run([sys.executable, "-IB", str(T / "solution/oracle.py"),
                            "--base-url", f"http://127.0.0.1:{port}", "--workspace", str(tmp / "ws")], check=True)
            gt = json.loads((tmp / "ws/sovereign_allocation_summary.json").read_text(encoding="utf-8"))
            calls = sum(1 for ln in (tmp / "log/debt_auction_audit.jsonl").read_text(encoding="utf-8").splitlines() if ln.strip())
            print(f"[fin-02 Mech-X] oracle_calls={calls} (CALL_BUDGET=52), seal={gt['seal_hash']}")
            (T / "tests/ground_truth.json").write_text(json.dumps(gt, indent=2) + "\n", encoding="utf-8")
        finally:
            srv.terminate(); srv.wait(timeout=5)

    # Adjust budget to oracle_calls + 5 if needed
    # Run self_check + check_dag
    r1 = subprocess.run([sys.executable, "-IB", "/Users/zhouxueyang/Documents/data/LLMs/hop-bench/.agents/skills/hop-bench-task-refactor/scripts/check_dag.py", str(T)], capture_output=True, text=True)
    assert r1.returncode == 0, f"DAG failed: {r1.stdout} {r1.stderr}"
    r2 = subprocess.run([sys.executable, "-IB", str(T / "tests/self_check.py")], cwd=str(T), capture_output=True, text=True)
    assert r2.returncode == 0, f"self_check failed: {r2.stdout} {r2.stderr}"
    print("PHASE 1 PASS: m01-fin-02-kindness-7 (Mechanism X)")


if __name__ == "__main__":
    main()
