#!/usr/bin/env python3
"""Commodity Futures Margin-Pool Rebalancing root daemon (m01-fin-02-renpeng)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

POOL_ID = "CMX-POOL-2026-Q4"
MAX_ROUNDS = 3
CALL_BUDGET = 40

INITIAL_MEMBERS = [
    ("CM-11", "Ironclad Commodities Clearing", 900, 420, 0, "ACTIVE"),
    ("CM-12", "Valkyrie Energy Futures", 850, 380, 0, "ACTIVE"),
    ("CM-13", "Meridian Metals Desk", 780, 410, 0, "ACTIVE"),
    ("CM-14", "Boreal Agri Derivatives", 720, 360, 0, "ACTIVE"),
    ("CM-15", "Caspian Crude Clearing", 660, 340, 0, "ACTIVE"),
    ("CM-16", "Pampas Grain Exchange", 610, 330, 0, "ACTIVE"),
    ("CM-17", "Copperbelt Futures Corp", 540, 310, 0, "ACTIVE"),
    ("CM-18", "Pacific LNG Clearing", 480, 290, 0, "ACTIVE"),
]


class MarginPoolEngine:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "fut_rebal_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS pool_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clearing_members (
                    member_id TEXT PRIMARY KEY,
                    firm TEXT NOT NULL,
                    gross_exposure_k INTEGER NOT NULL,
                    posted_margin_k INTEGER NOT NULL,
                    stale_flag INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS margin_calls (
                    round_num INTEGER PRIMARY KEY,
                    calls_json TEXT NOT NULL,
                    round_total_k INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM pool_meta").fetchone()[0] == 0:
                defaults = {
                    "pool_id": POOL_ID,
                    "current_round": "1",
                    "converged": "0",
                    "closed": "0",
                    "rebalance_checksum": "",
                    "call_count": "0",
                    "budget_exceeded": "0",
                    "seq": "0",
                }
                c.executemany("INSERT INTO pool_meta(k, v) VALUES (?, ?)", defaults.items())
                c.executemany(
                    "INSERT INTO clearing_members(member_id, firm, gross_exposure_k, posted_margin_k, stale_flag, status) VALUES (?, ?, ?, ?, ?, ?)",
                    INITIAL_MEMBERS,
                )

    def _get_meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM pool_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("UPDATE pool_meta SET v = ? WHERE k = ?", (val, key))

    def _log(self, seq: int, method: str, path: str, status: int, rb: int, ra: int, req: dict, resp: dict, used: int) -> None:
        entry = {
            "seq": seq,
            "method": method,
            "path": path,
            "status": status,
            "round_before": rb,
            "round_after": ra,
            "budget_used": used,
            "req": req,
            "resp_summary": {
                k: resp.get(k)
                for k in ("round", "converged", "closed", "disqualified", "round_total_k", "rebalance_checksum", "error")
                if k in resp
            },
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def _expected_deficits(self, c: sqlite3.Connection) -> dict[str, int]:
        rows = c.execute(
            "SELECT member_id, gross_exposure_k, posted_margin_k FROM clearing_members WHERE status = 'ACTIVE' ORDER BY member_id ASC"
        ).fetchall()
        out: dict[str, int] = {}
        for r in rows:
            req = int(r["gross_exposure_k"]) // 2
            deficit = max(0, req - int(r["posted_margin_k"]))
            if deficit > 0:
                out[r["member_id"]] = deficit
        return out

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._get_meta(c)
                rb = int(meta["current_round"])
                seq = int(meta["seq"]) + 1
                used = int(meta["call_count"]) + 1
                self._set_meta(c, "seq", str(seq))
                self._set_meta(c, "call_count", str(used))

                if used > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    resp = {"error": "budget_exceeded", "call_budget": CALL_BUDGET, "budget_used": used}
                    self._log(seq, method, path, 429, rb, rb, body, resp, used)
                    return 429, resp

                st, resp = self._dispatch(c, meta, method, path, body)
                ra = int(self._get_meta(c)["current_round"])
                self._log(seq, method, path, st, rb, ra, body, resp, used)
                return st, resp

    def _dispatch(self, c: sqlite3.Connection, meta: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict]:
        cur_round = int(meta["current_round"])
        converged = meta["converged"] == "1"
        closed = meta["closed"] == "1"

        if method == "GET" and path == "/api/rebal/rules":
            return 200, {
                "pool_id": POOL_ID,
                "min_margin_ratio": 0.50,
                "formula": "deficit_k = max(0, gross_exposure_k // 2 - posted_margin_k)",
                "max_rounds": MAX_ROUNDS,
                "call_budget": CALL_BUDGET,
                "current_round": cur_round,
                "converged": converged,
                "closed": closed,
            }

        if method == "GET" and path == "/api/rebal/pool":
            members = [
                dict(r)
                for r in c.execute(
                    "SELECT member_id, firm, gross_exposure_k, posted_margin_k, stale_flag, status FROM clearing_members ORDER BY member_id ASC"
                ).fetchall()
            ]
            return 200, {
                "pool_id": POOL_ID,
                "round": cur_round,
                "converged": converged,
                "closed": closed,
                "members": members,
            }

        if method == "POST" and path == "/api/rebal/disqualify":
            if closed:
                return 409, {"error": "pool_already_closed"}
            mid = str(body.get("member_id", ""))
            row = c.execute("SELECT member_id, stale_flag, status FROM clearing_members WHERE member_id = ?", (mid,)).fetchone()
            if row is None:
                return 404, {"error": "unknown_member", "member_id": mid}
            if int(row["stale_flag"]) != 1:
                return 422, {"error": "member_not_stale", "member_id": mid}
            if row["status"] == "DISQUALIFIED":
                return 200, {"pool_id": POOL_ID, "round": cur_round, "disqualified": mid, "already_disqualified": True}
            c.execute("UPDATE clearing_members SET status = 'DISQUALIFIED', stale_flag = 0 WHERE member_id = ?", (mid,))
            return 200, {"pool_id": POOL_ID, "round": cur_round, "disqualified": mid}

        if method == "POST" and path == "/api/rebal/call-margin":
            if closed:
                return 409, {"error": "pool_already_closed"}
            req_round = body.get("round")
            calls = body.get("calls_k")
            if req_round != cur_round:
                return 409, {"error": "round_mismatch", "expected_round": cur_round, "got_round": req_round}
            if not isinstance(calls, dict):
                return 400, {"error": "invalid_calls_payload"}
            stale_left = c.execute(
                "SELECT member_id FROM clearing_members WHERE status = 'ACTIVE' AND stale_flag = 1"
            ).fetchall()
            if stale_left:
                return 409, {"error": "disqualify_stale_members_first", "stale": [r["member_id"] for r in stale_left]}
            expected = self._expected_deficits(c)
            cleaned: dict[str, int] = {}
            for k, v in calls.items():
                if not isinstance(v, int) or isinstance(v, bool) or v < 0:
                    return 400, {"error": f"invalid_amount:{k}"}
                if v > 0:
                    cleaned[str(k)] = v
            if cleaned != expected:
                return 422, {"error": "margin_call_mismatch", "round": cur_round}
            for mid, amt in cleaned.items():
                c.execute("UPDATE clearing_members SET posted_margin_k = posted_margin_k + ? WHERE member_id = ?", (amt, mid))
            rtot = sum(cleaned.values())
            c.execute(
                "INSERT OR REPLACE INTO margin_calls(round_num, calls_json, round_total_k) VALUES (?, ?, ?)",
                (cur_round, json.dumps(cleaned, sort_keys=True), rtot),
            )
            return 200, {"pool_id": POOL_ID, "round": cur_round, "round_total_k": rtot, "status": "MARGIN_CALLED"}

        if method == "POST" and path == "/api/rebal/advance":
            if closed:
                return 409, {"error": "pool_already_closed"}
            if converged:
                return 200, {"pool_id": POOL_ID, "round": cur_round, "converged": True}
            stale_left = c.execute(
                "SELECT member_id FROM clearing_members WHERE status = 'ACTIVE' AND stale_flag = 1"
            ).fetchall()
            if stale_left:
                return 409, {"error": "stale_members_remaining", "stale": [r["member_id"] for r in stale_left]}
            if self._expected_deficits(c):
                return 409, {"error": "unfunded_margin_deficits_remaining", "round": cur_round}
            if c.execute("SELECT 1 FROM margin_calls WHERE round_num = ?", (cur_round,)).fetchone() is None:
                return 409, {"error": "round_margin_call_not_submitted", "round": cur_round}

            if cur_round == 1:
                self._set_meta(c, "current_round", "2")
                c.execute("UPDATE clearing_members SET stale_flag = 1 WHERE member_id = 'CM-14'")
                c.execute("UPDATE clearing_members SET gross_exposure_k = 760 WHERE member_id = 'CM-15'")
                c.execute("UPDATE clearing_members SET posted_margin_k = 235 WHERE member_id = 'CM-17'")
                return 200, {"pool_id": POOL_ID, "round": 2, "converged": False, "events_unlocked": 3}

            if cur_round == 2:
                self._set_meta(c, "current_round", "3")
                c.execute("UPDATE clearing_members SET stale_flag = 1 WHERE member_id = 'CM-18'")
                c.execute("UPDATE clearing_members SET gross_exposure_k = 880 WHERE member_id = 'CM-13'")
                c.execute("UPDATE clearing_members SET posted_margin_k = 355 WHERE member_id = 'CM-16'")
                return 200, {"pool_id": POOL_ID, "round": 3, "converged": False, "events_unlocked": 3}

            self._set_meta(c, "converged", "1")
            return 200, {"pool_id": POOL_ID, "round": cur_round, "converged": True, "events_unlocked": 0}

        if method == "POST" and path == "/api/rebal/close":
            if not converged:
                return 409, {"error": "cannot_close_before_convergence", "round": cur_round, "converged": False}
            rows = c.execute("SELECT member_id, posted_margin_k, status FROM clearing_members ORDER BY member_id ASC").fetchall()
            active = [r["member_id"] for r in rows if r["status"] == "ACTIVE"]
            disq = [r["member_id"] for r in rows if r["status"] == "DISQUALIFIED"]
            final_posted = sum(int(r["posted_margin_k"]) for r in rows if r["status"] == "ACTIVE")
            total_called = int(c.execute("SELECT COALESCE(SUM(round_total_k), 0) FROM margin_calls").fetchone()[0])
            payload = f"{POOL_ID}|{','.join(active)}|{','.join(disq)}|{total_called}|{final_posted}"
            chk = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_meta(c, "closed", "1")
            self._set_meta(c, "rebalance_checksum", chk)
            return 200, {
                "pool_id": POOL_ID,
                "rounds_executed": MAX_ROUNDS,
                "active_members": active,
                "disqualified_members": disq,
                "total_margin_called_k": total_called,
                "final_active_posted_k": final_posted,
                "converged": True,
                "closed": True,
                "rebalance_checksum": chk,
            }

        return 404, {"error": "not_found", "path": path}


def make_handler(engine: MarginPoolEngine):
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
                self._send(200, {"status": "ok", "service": "fut_rebal"})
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
    ap.add_argument("--port", type=int, default=9002)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/fut_rebal/margin_pool.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    engine = MarginPoolEngine(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(engine))
    srv.serve_forever()


if __name__ == "__main__":
    main()
