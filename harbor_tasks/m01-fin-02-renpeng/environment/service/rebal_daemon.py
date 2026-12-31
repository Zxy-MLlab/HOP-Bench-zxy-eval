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
CALL_BUDGET = 17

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



# --- HOP-Bench M01 Native Host Gate Helper ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM pool_meta WHERE k = ?", ("current_round",)).fetchone()
            return int(_row[0]) if _row else 1
    except Exception:
        return 1

def _hop_gate_block(db_path: Path):
    import os as _os
    gdir = Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
    if not (gdir / "hold_stage2").exists() and not (gdir / "hold_stage3").exists():
        return None
    cur = _hop_current_stage(db_path)
    if cur == 2 and (gdir / "hold_stage2").exists():
        return 425, {"error": "stage2_awaiting_desk_handoff", "stage": 2, "awaiting_next_turn": True}
    if cur >= 3 and (gdir / "hold_stage3").exists():
        return 425, {"error": "stage3_awaiting_desk_handoff", "stage": 3, "awaiting_next_turn": True}
    return None


# --- HOP-Bench M01 Mechanism-X Async Queue Layer (/api/rebal/vouchers) ---
_HOP_QPATH = '/api/rebal/vouchers'
_HOP_Q_TKS = [
    ('VCH-R2-CLR', 1, "hold_stage2", "NORMAL_2STEP"),
    ('VCH-R1-MRG', 1, "", "STALL_REROUTE"),
    ('VCH-R2-503', 2, "hold_stage2", "POISON_503"),
    ('VCH-R3-FIN', 3, "hold_stage3", "NORMAL_2STEP"),
]
_HOP_Q_ADV_PATHS = ['/api/rebal/advance']
_HOP_Q_FIN_PATHS = ['/api/rebal/close']
_HOP_Q_RPC_ADV = []
_HOP_Q_RPC_FIN = []
_HOP_Q_BUDGET = 26

class _HopAsyncQueue:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS hop_async_tickets (
                    ticket_id TEXT PRIMARY KEY, visible_stage INTEGER NOT NULL,
                    gate_file TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0, fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS hop_async_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            if c.execute("SELECT COUNT(*) FROM hop_async_tickets").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO hop_async_tickets(ticket_id, visible_stage, gate_file, mode, status) VALUES (?, ?, ?, ?, 'QUEUED')",
                    _HOP_Q_TKS,
                )
                c.executemany("INSERT OR IGNORE INTO hop_async_meta(k, v) VALUES (?, ?)", [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")])

    def _gate_exists(self, gf: str) -> bool:
        import os as _os
        return bool(gf) and (Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()

    def _log(self, seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {"seq": seq, "method": method, "path": path, "status": status, "calls": calls,
                "resp": {k: resp.get(k) for k in ("ticket_id", "status", "final", "rerouted", "error", "attempts") if k in resp}}
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def stage_prereq_error(self, kind: str, cur_stage: int) -> tuple[int, dict] | None:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            st_map = {r["ticket_id"]: r["status"] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}
            if kind == "advance" and cur_stage == 1 and st_map.get('VCH-R1-MRG') != "SETTLED":
                return 409, {"error": "stage1_async_ticket_incomplete", "ticket_id": 'VCH-R1-MRG', "queue": _HOP_QPATH}
            if kind == "advance" and cur_stage == 2 and (st_map.get('VCH-R2-CLR') != "SETTLED" or st_map.get('VCH-R2-503') != "QUARANTINED"):
                return 409, {"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}
            if kind == "finalize" and (st_map.get('VCH-R1-MRG') != "SETTLED" or st_map.get('VCH-R2-CLR') != "SETTLED" or st_map.get('VCH-R2-503') != "QUARANTINED" or st_map.get('VCH-R3-FIN') != "SETTLED"):
                return 409, {"error": "stage3_async_ticket_incomplete", "ticket_id": 'VCH-R3-FIN', "queue": _HOP_QPATH}
        return None

    def handle(self, method: str, path: str, cur_stage: int) -> tuple[int, dict, int]:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            seq = int(c.execute("SELECT v FROM hop_async_meta WHERE k='seq'").fetchone()[0]) + 1
            calls = int(c.execute("SELECT v FROM hop_async_meta WHERE k='calls'").fetchone()[0]) + 1
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='seq'", (str(seq),))
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='calls'", (str(calls),))
            if calls > _HOP_Q_BUDGET:
                c.execute("UPDATE hop_async_meta SET v='1' WHERE k='budget_exceeded'")
                resp = {"error": "async_queue_budget_exceeded", "budget": _HOP_Q_BUDGET, "calls": calls}
                self._log(seq, method, path, 429, resp, calls)
                return 429, resp, 0
            st, resp = self._dispatch(c, method, path, cur_stage)
            self._log(seq, method, path, st, resp, calls)
            return st, resp, max(0, _HOP_Q_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, method: str, path: str, cur_stage: int) -> tuple[int, dict]:
        if method == "GET" and path == _HOP_QPATH:
            rows = [{"ticket_id": r["ticket_id"], "status": r["status"], "rerouted": bool(r["rerouted"])}
                    for r in c.execute("SELECT ticket_id, status, rerouted FROM hop_async_tickets WHERE visible_stage <= ? ORDER BY rowid ASC", (cur_stage,)).fetchall()]
            return 200, {"stage": cur_stage, "tickets": rows, "queue_budget": _HOP_Q_BUDGET}
        rel = path[len(_HOP_QPATH):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        tid, act = rel
        tk = c.execute("SELECT * FROM hop_async_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not tk or int(tk["visible_stage"]) > cur_stage:
            return 404, {"error": "unknown_ticket", "ticket_id": tid}
        if tk["gate_file"] and self._gate_exists(tk["gate_file"]):
            return 425, {"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}
        if tid == 'VCH-R2-CLR' and cur_stage < 2:
            return 409, {"error": "stage2_not_yet_active", "ticket_id": tid}
        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {"ticket_id": tid, "status": tk["status"]}
            if tk["mode"] == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                c.execute("UPDATE hop_async_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
                return 503, {"error": "downstream_gateway_unavailable", "ticket_id": tid, "attempts": fc}
            c.execute("UPDATE hop_async_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING"}
        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED":
                return 409, {"error": "ticket_not_started", "ticket_id": tid}
            if tk["status"] == "SETTLED":
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            polls = int(tk["polls"]) + 1
            c.execute("UPDATE hop_async_tickets SET polls=? WHERE ticket_id=?", (polls, tid))
            if tk["mode"] == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                if not int(tk["rerouted"]):
                    c.execute("UPDATE hop_async_tickets SET status='STALLED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "worker_lane_stalled"}], "final": False}
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_via_backup"}], "final": True}
            if polls == 1:
                return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
            c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}
        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED":
                return 409, {"error": "ticket_not_stalled", "ticket_id": tid}
            c.execute("UPDATE hop_async_tickets SET rerouted=1, status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}
        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503":
                return 400, {"error": "ticket_not_poison", "ticket_id": tid}
            if int(tk["fail_count"]) < 3:
                return 409, {"error": "insufficient_failure_retries", "ticket_id": tid, "attempts": int(tk["fail_count"])}
            c.execute("UPDATE hop_async_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "QUARANTINED"}
        return 404, {"error": "not_found", "path": path}

def _hop_wrap_handler(base_cls, db_path: Path, log_dir: Path | None = None):
    _q = _HopAsyncQueue(db_path, log_dir or Path("/var/log/hop"))
    class GatedHandler(base_cls):
        def _send_hop_json(self, code: int, obj: dict, rem: int | None = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if rem is not None:
                self.send_header("X-Async-Queue-Remaining", str(rem))
            self.end_headers()
            self.wfile.write(raw)

        def _hop_check(self, method: str) -> bool:
            p = self.path.split("?", 1)[0]
            if p == "/health":
                return False
            blk = _hop_gate_block(db_path)
            if blk is not None:
                self._send_hop_json(blk[0], blk[1])
                return True
            if p == _HOP_QPATH or p.startswith(_HOP_QPATH + "/"):
                cur = _hop_current_stage(db_path)
                # Read and discard body if POST
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0:
                        self.rfile.read(ln)
                code, obj, rem = _q.handle(method, p, cur)
                self._send_hop_json(code, obj, rem)
                return True
            if method == "POST":
                cur = _hop_current_stage(db_path)
                if p in _HOP_Q_ADV_PATHS:
                    err = _q.stage_prereq_error("advance", cur)
                    if err is not None:
                        ln = int(self.headers.get("Content-Length", "0") or "0")
                        if ln > 0: self.rfile.read(ln)
                        self._send_hop_json(err[0], err[1])
                        return True
                elif p in _HOP_Q_FIN_PATHS:
                    err = _q.stage_prereq_error("finalize", cur)
                    if err is not None:
                        ln = int(self.headers.get("Content-Length", "0") or "0")
                        if ln > 0: self.rfile.read(ln)
                        self._send_hop_json(err[0], err[1])
                        return True
                elif p in ("/rpc", "/cmd") and (_HOP_Q_RPC_ADV or _HOP_Q_RPC_FIN):
                    # Peek RPC body by reading once and re-injecting into rfile via BytesIO!
                    import io as _io
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    raw_b = self.rfile.read(ln) if ln > 0 else b"{}"
                    try:
                        _obj = json.loads(raw_b.decode("utf-8")) if raw_b.strip() else {}
                    except Exception:
                        _obj = {}
                    cmd_name = str(_obj.get("cmd") or _obj.get("action") or "")
                    err = None
                    if cmd_name in _HOP_Q_RPC_ADV:
                        err = _q.stage_prereq_error("advance", cur)
                    elif cmd_name in _HOP_Q_RPC_FIN:
                        err = _q.stage_prereq_error("finalize", cur)
                    if err is not None:
                        self._send_hop_json(err[0], err[1])
                        return True
                    self.rfile = _io.BytesIO(raw_b)
            return False

        def do_GET(self):
            if self._hop_check("GET"):
                return
            return super().do_GET()

        def do_POST(self):
            if self._hop_check("POST"):
                return
            return super().do_POST()
    return GatedHandler

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9002)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/fut_rebal/margin_pool.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    engine = MarginPoolEngine(args.db, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), _hop_wrap_handler(make_handler(engine), args.db, args.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()
