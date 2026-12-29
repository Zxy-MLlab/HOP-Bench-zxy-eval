#!/usr/bin/env python3
"""Root-isolated daemon for m01-fin-07-fyzev (Corporate Syndicate Revolving Credit Drawdown Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FACILITY_ID = "RCF-2026-EURO-07"
TARGET_DRAWDOWN_USD = 24_000_000
CALL_BUDGET = 40

INITIAL_LENDERS = [
    ("LND-01", "Nordstern Landesbank", "EUR", 4_000_000, 4_500_000),
    ("LND-02", "Meridian Merchant Bank", "USD", 3_500_000, 4_500_000),
    ("LND-03", "Helvetia Credit AG", "CHF", 3_000_000, 3_500_000),
    ("LND-04", "Pacific Rim Corporate", "JPY", 2_500_000, 3_000_000),
    ("LND-05", "Thames Valley Capital", "GBP", 3_000_000, 3_800_000),
    ("LND-06", "Lone Star Commercial", "USD", 3_000_000, 4_200_000),
    ("LND-07", "Laurentian Syndicate", "CAD", 2_500_000, 3_200_000),
    ("LND-08", "Iberia Banco Corporativo", "EUR", 2_500_000, 3_000_000),
]

GATED_ROUND_EVENTS = {
    1: {
        "clawbacks": [
            ("LND-01", 600_000, "EUR_FX_VALUATION_HAIRCUT"),
            ("LND-04", 400_000, "JPY_FX_VALUATION_HAIRCUT"),
        ],
        "reallocation_targets": [
            {"lender_id": "LND-02", "recommended_usd": 600_000},
            {"lender_id": "LND-06", "recommended_usd": 400_000},
        ],
    },
    2: {
        "clawbacks": [
            ("LND-03", 500_000, "CHF_COLLATERAL_HAIRCUT"),
            ("LND-08", 300_000, "EUR_LATE_MARGIN_HAIRCUT"),
        ],
        "reallocation_targets": [
            {"lender_id": "LND-05", "recommended_usd": 500_000},
            {"lender_id": "LND-07", "recommended_usd": 300_000},
        ],
    },
    3: {
        "clawbacks": [
            ("LND-05", 300_000, "GBP_VOLATILITY_HAIRCUT"),
        ],
        "reallocation_targets": [
            {"lender_id": "LND-06", "recommended_usd": 300_000},
        ],
    },
}


class SyndicateState:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_path = self.log_dir / "rev_draw_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS facility_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lenders (
                    lender_id TEXT PRIMARY KEY,
                    bank_name TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    initial_draw_usd INTEGER NOT NULL,
                    drawn_usd INTEGER NOT NULL,
                    max_capacity_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clawback_events (
                    round_num INTEGER NOT NULL,
                    lender_id TEXT NOT NULL,
                    haircut_usd INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (round_num, lender_id)
                );
                CREATE TABLE IF NOT EXISTS reallocations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    lender_id TEXT NOT NULL,
                    amount_usd INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM facility_meta").fetchone()[0] == 0:
                meta = {
                    "facility_id": FACILITY_ID,
                    "target_drawdown_usd": str(TARGET_DRAWDOWN_USD),
                    "current_round": "1",
                    "converged": "0",
                    "finalized": "0",
                    "seal_digest": "",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                }
                c.executemany("INSERT INTO facility_meta (k, v) VALUES (?, ?)", meta.items())
                c.executemany(
                    "INSERT INTO lenders (lender_id, bank_name, currency, initial_draw_usd, drawn_usd, max_capacity_usd) VALUES (?, ?, ?, ?, ?, ?)",
                    [(lid, name, ccy, init_d, init_d, cap) for lid, name, ccy, init_d, cap in INITIAL_LENDERS],
                )
                for lid, amt, reason in GATED_ROUND_EVENTS[1]["clawbacks"]:
                    c.execute(
                        "INSERT INTO clawback_events (round_num, lender_id, haircut_usd, reason, status) VALUES (1, ?, ?, ?, 'PENDING')",
                        (lid, amt, reason),
                    )
                c.commit()

    def _get_meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM facility_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("INSERT OR REPLACE INTO facility_meta (k, v) VALUES (?, ?)", (key, val))

    def _append_audit(self, cmd: str, args: dict, status: int, rnd: int, converged: bool, calls_used: int, detail: dict) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "cmd": cmd,
            "args": args,
            "status": status,
            "round": rnd,
            "converged": converged,
            "calls_used": calls_used,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def handle_cmd(self, cmd: str, args: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._get_meta(c)
                calls_used = int(meta["calls_used"]) + 1
                self._set_meta(c, "calls_used", str(calls_used))
                cur_round = int(meta["current_round"])
                converged = meta["converged"] == "1"

                if calls_used > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    c.commit()
                    body = {
                        "error": "call_budget_exceeded",
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                    }
                    self._append_audit(cmd, args, 429, cur_round, converged, calls_used, body)
                    return 429, body

                total_drawn = int(c.execute("SELECT SUM(drawn_usd) FROM lenders").fetchone()[0])
                shortfall = TARGET_DRAWDOWN_USD - total_drawn
                pending_cb = int(
                    c.execute(
                        "SELECT COUNT(*) FROM clawback_events WHERE round_num=? AND status='PENDING'",
                        (cur_round,),
                    ).fetchone()[0]
                )

                if cmd == "facility":
                    body = {
                        "facility_id": FACILITY_ID,
                        "target_drawdown_usd": TARGET_DRAWDOWN_USD,
                        "current_total_drawn_usd": total_drawn,
                        "shortfall_usd": shortfall,
                        "current_round": cur_round,
                        "pending_clawbacks": pending_cb,
                        "converged": converged,
                        "finalized": meta["finalized"] == "1",
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                    }
                    status = 200
                elif cmd == "lenders":
                    rows = c.execute("SELECT * FROM lenders ORDER BY lender_id").fetchall()
                    body = {
                        "current_round": cur_round,
                        "lenders": [
                            {
                                "lender_id": r["lender_id"],
                                "bank_name": r["bank_name"],
                                "currency": r["currency"],
                                "drawn_usd": r["drawn_usd"],
                                "max_capacity_usd": r["max_capacity_usd"],
                                "headroom_usd": r["max_capacity_usd"] - r["drawn_usd"],
                            }
                            for r in rows
                        ],
                    }
                    status = 200
                elif cmd == "events":
                    ev_rows = c.execute(
                        "SELECT round_num, lender_id, haircut_usd, reason, status FROM clawback_events WHERE round_num=? ORDER BY lender_id",
                        (cur_round,),
                    ).fetchall()
                    body = {
                        "round": cur_round,
                        "converged": converged,
                        "shortfall_usd": shortfall,
                        "clawbacks": [dict(r) for r in ev_rows],
                        "reallocation_targets": [] if converged else GATED_ROUND_EVENTS[cur_round]["reallocation_targets"],
                    }
                    status = 200
                elif cmd == "clawback":
                    lid = str(args.get("lender", "")).strip()
                    ev = c.execute(
                        "SELECT * FROM clawback_events WHERE round_num=? AND lender_id=?",
                        (cur_round, lid),
                    ).fetchone()
                    if not ev:
                        status, body = 400, {"error": "no_clawback_for_lender_in_round", "round": cur_round, "lender_id": lid}
                    elif ev["status"] == "APPLIED":
                        status, body = 409, {"error": "clawback_already_applied", "round": cur_round, "lender_id": lid}
                    else:
                        c.execute(
                            "UPDATE lenders SET drawn_usd = drawn_usd - ? WHERE lender_id = ?",
                            (ev["haircut_usd"], lid),
                        )
                        c.execute(
                            "UPDATE clawback_events SET status = 'APPLIED' WHERE round_num=? AND lender_id=?",
                            (cur_round, lid),
                        )
                        new_drawn = int(c.execute("SELECT drawn_usd FROM lenders WHERE lender_id=?", (lid,)).fetchone()[0])
                        new_total = int(c.execute("SELECT SUM(drawn_usd) FROM lenders").fetchone()[0])
                        status = 200
                        body = {
                            "round": cur_round,
                            "lender_id": lid,
                            "haircut_usd": ev["haircut_usd"],
                            "new_drawn_usd": new_drawn,
                            "shortfall_usd": TARGET_DRAWDOWN_USD - new_total,
                        }
                elif cmd == "reallocate":
                    lid = str(args.get("lender", "")).strip()
                    try:
                        amt = int(args.get("amount", 0))
                    except (TypeError, ValueError):
                        amt = 0
                    row = c.execute("SELECT * FROM lenders WHERE lender_id=?", (lid,)).fetchone()
                    if converged:
                        status, body = 409, {"error": "already_converged"}
                    elif not row or amt <= 0:
                        status, body = 400, {"error": "invalid_lender_or_amount", "lender_id": lid, "amount": amt}
                    elif amt > shortfall:
                        status, body = 400, {"error": "exceeds_shortfall", "shortfall_usd": shortfall, "requested_usd": amt}
                    elif row["drawn_usd"] + amt > row["max_capacity_usd"]:
                        status, body = 400, {
                            "error": "exceeds_lender_capacity",
                            "lender_id": lid,
                            "headroom_usd": row["max_capacity_usd"] - row["drawn_usd"],
                        }
                    else:
                        c.execute("UPDATE lenders SET drawn_usd = drawn_usd + ? WHERE lender_id=?", (amt, lid))
                        c.execute(
                            "INSERT INTO reallocations (round_num, lender_id, amount_usd) VALUES (?, ?, ?)",
                            (cur_round, lid, amt),
                        )
                        new_drawn = row["drawn_usd"] + amt
                        new_total = int(c.execute("SELECT SUM(drawn_usd) FROM lenders").fetchone()[0])
                        status = 200
                        body = {
                            "round": cur_round,
                            "lender_id": lid,
                            "reallocated_usd": amt,
                            "new_drawn_usd": new_drawn,
                            "shortfall_usd": TARGET_DRAWDOWN_USD - new_total,
                        }
                elif cmd == "advance":
                    if converged:
                        status, body = 409, {"error": "already_converged", "round": cur_round, "converged": True}
                    elif pending_cb > 0:
                        status, body = 400, {"error": "pending_clawbacks_remaining", "pending_clawbacks": pending_cb}
                    elif shortfall != 0:
                        status, body = 400, {"error": "shortfall_not_zero", "shortfall_usd": shortfall}
                    elif cur_round < 3:
                        next_round = cur_round + 1
                        self._set_meta(c, "current_round", str(next_round))
                        for lid, amt, reason in GATED_ROUND_EVENTS[next_round]["clawbacks"]:
                            c.execute(
                                "INSERT INTO clawback_events (round_num, lender_id, haircut_usd, reason, status) VALUES (?, ?, ?, ?, 'PENDING')",
                                (next_round, lid, amt, reason),
                            )
                        cur_round = next_round
                        status = 200
                        body = {
                            "advanced_to_round": next_round,
                            "converged": False,
                            "new_pending_clawbacks": len(GATED_ROUND_EVENTS[next_round]["clawbacks"]),
                            "message": f"Round {next_round} unlocked with new FX haircut clawbacks.",
                        }
                    else:
                        self._set_meta(c, "converged", "1")
                        converged = True
                        status = 200
                        body = {
                            "round": cur_round,
                            "converged": True,
                            "shortfall_usd": 0,
                            "message": "All 3 drawdown rounds settled; syndicate drawdown converged.",
                        }
                elif cmd == "verify":
                    budget_ok = calls_used <= CALL_BUDGET and meta["budget_exceeded"] == "0"
                    status = 200
                    body = {
                        "facility_id": FACILITY_ID,
                        "rounds_completed": cur_round,
                        "converged": converged,
                        "shortfall_usd": shortfall,
                        "pending_clawbacks": pending_cb,
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                        "budget_ok": budget_ok,
                        "ready_to_finalize": bool(converged and shortfall == 0 and pending_cb == 0 and budget_ok),
                    }
                elif cmd == "finalize":
                    if not converged or shortfall != 0 or pending_cb != 0:
                        status, body = 400, {"error": "cannot_finalize_before_convergence", "converged": converged, "shortfall_usd": shortfall}
                    else:
                        rows = c.execute("SELECT lender_id, drawn_usd FROM lenders ORDER BY lender_id").fetchall()
                        allocs = {r["lender_id"]: int(r["drawn_usd"]) for r in rows}
                        cb_rows = c.execute(
                            "SELECT round_num, lender_id, haircut_usd FROM clawback_events WHERE status='APPLIED' ORDER BY round_num, lender_id"
                        ).fetchall()
                        payload = f"{FACILITY_ID}|{cur_round}|{total_drawn}|{','.join(f'{k}:{v}' for k, v in sorted(allocs.items()))}"
                        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                        self._set_meta(c, "finalized", "1")
                        self._set_meta(c, "seal_digest", digest)
                        status = 200
                        body = {
                            "facility_id": FACILITY_ID,
                            "rounds_completed": cur_round,
                            "target_drawdown_usd": TARGET_DRAWDOWN_USD,
                            "final_total_drawn_usd": total_drawn,
                            "clawbacks_applied": [
                                {"round": r["round_num"], "lender_id": r["lender_id"], "haircut_usd": r["haircut_usd"]}
                                for r in cb_rows
                            ],
                            "final_lender_allocations": allocs,
                            "converged": True,
                            "seal_digest": digest,
                        }
                else:
                    status, body = 400, {"error": "unknown_command", "cmd": cmd}

                c.commit()
                self._append_audit(cmd, args, status, cur_round, converged, calls_used, body)
                return status, body


def make_handler(state: SyndicateState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send_json(self, code: int, data: dict) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send_json(200, {"status": "ok", "facility_id": FACILITY_ID})
            else:
                self._send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            if self.path != "/cmd":
                self._send_json(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8"))
            except Exception:
                self._send_json(400, {"error": "invalid_json"})
                return
            cmd = str(req.get("cmd", ""))
            args = req.get("args") or {}
            code, resp = state.handle_cmd(cmd, args)
            self._send_json(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9004)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/rev_draw/syndicate.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    state = SyndicateState(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(state))
    srv.serve_forever()


if __name__ == "__main__":
    main()
