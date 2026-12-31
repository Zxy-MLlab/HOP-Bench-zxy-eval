#!/usr/bin/env python3
"""HTTP+SQLite catastrophe reinsurance settlement server for m01-fin-13-dhtaaa123."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

EVENT_ID = "CAT-2026-ATL-13"
TARGET_CEDED_USD = 160_000_000
CALL_BUDGET = 24

INITIAL_TREATIES = [
    ("TRT-A1", "Bermuda Cat Re", "L1_PRIMARY", 25_000_000, 30_000_000),
    ("TRT-A2", "Zurich Alpine Re", "L1_PRIMARY", 20_000_000, 26_000_000),
    ("TRT-B1", "Lloyds Syndicate 4120", "L2_EXCESS", 22_000_000, 28_000_000),
    ("TRT-B2", "Hannover Tempest AG", "L2_EXCESS", 18_000_000, 24_000_000),
    ("TRT-C1", "Tokio Marine Cat", "L3_UPPER", 20_000_000, 26_000_000),
    ("TRT-C2", "Arch Atlantic Re", "L3_UPPER", 20_000_000, 27_000_000),
    ("TRT-D1", "Everest Retrocession", "L4_TOP", 18_000_000, 25_000_000),
    ("TRT-D2", "Renaissance Storm Re", "L4_TOP", 17_000_000, 24_000_000),
]

GATED_WAVES = {
    1: {
        "clawbacks": [
            ("TRT-A1", 4_000_000, "SUBROGATION_RECOVERY_CLAWBACK"),
            ("TRT-B2", 2_000_000, "DEDUCTIBLE_DISPUTE_ADJUSTMENT"),
        ],
        "topup_plan": [
            {"treaty_id": "TRT-A2", "amount_usd": 4_000_000},
            {"treaty_id": "TRT-B1", "amount_usd": 2_000_000},
        ],
    },
    2: {
        "clawbacks": [
            ("TRT-C1", 3_000_000, "LATE_ADJUSTER_SURVEY_CLAWBACK"),
            ("TRT-D2", 2_000_000, "COINSURANCE_RECALC_CLAWBACK"),
        ],
        "topup_plan": [
            {"treaty_id": "TRT-C2", "amount_usd": 3_000_000},
            {"treaty_id": "TRT-D1", "amount_usd": 2_000_000},
        ],
    },
    3: {
        "clawbacks": [
            ("TRT-B1", 2_000_000, "FINAL_SALVAGE_OFFSET_CLAWBACK"),
        ],
        "topup_plan": [
            {"treaty_id": "TRT-D1", "amount_usd": 2_000_000},
        ],
    },
}


class CatReinsStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_path = self.log_dir / "cat_reins_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS program_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS treaties (
                    treaty_id TEXT PRIMARY KEY,
                    reinsurer TEXT NOT NULL,
                    layer_band TEXT NOT NULL,
                    initial_ceded_usd INTEGER NOT NULL,
                    ceded_usd INTEGER NOT NULL,
                    max_limit_usd INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wave_clawbacks (
                    wave_num INTEGER NOT NULL,
                    treaty_id TEXT NOT NULL,
                    clawback_usd INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL,
                    PRIMARY KEY (wave_num, treaty_id)
                );
                CREATE TABLE IF NOT EXISTS layer_topups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave_num INTEGER NOT NULL,
                    treaty_id TEXT NOT NULL,
                    amount_usd INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM program_meta").fetchone()[0] == 0:
                meta = {
                    "event_id": EVENT_ID,
                    "target_ceded_usd": str(TARGET_CEDED_USD),
                    "current_wave": "1",
                    "converged": "0",
                    "closed": "0",
                    "settlement_digest": "",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                }
                c.executemany("INSERT INTO program_meta (k, v) VALUES (?, ?)", meta.items())
                c.executemany(
                    "INSERT INTO treaties (treaty_id, reinsurer, layer_band, initial_ceded_usd, ceded_usd, max_limit_usd) VALUES (?, ?, ?, ?, ?, ?)",
                    [(tid, name, band, init_c, init_c, lim) for tid, name, band, init_c, lim in INITIAL_TREATIES],
                )
                for tid, amt, reason in GATED_WAVES[1]["clawbacks"]:
                    c.execute(
                        "INSERT INTO wave_clawbacks (wave_num, treaty_id, clawback_usd, reason, status) VALUES (1, ?, ?, ?, 'PENDING')",
                        (tid, amt, reason),
                    )
                c.commit()

    def _meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM program_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, k: str, v: str) -> None:
        c.execute("INSERT OR REPLACE INTO program_meta (k, v) VALUES (?, ?)", (k, v))

    def _log(self, method: str, path: str, req: dict, status: int, wave: int, converged: bool, calls_used: int, resp: dict) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "method": method,
            "path": path,
            "req": req,
            "status": status,
            "wave": wave,
            "converged": converged,
            "calls_used": calls_used,
            "resp": resp,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def dispatch(self, method: str, raw_path: str, req: dict) -> tuple[int, dict]:
        path = urlparse(raw_path).path.rstrip("/") or "/"
        with self.lock:
            with self._conn() as c:
                meta = self._meta(c)
                calls_used = int(meta["calls_used"]) + 1
                self._set_meta(c, "calls_used", str(calls_used))
                wave = int(meta["current_wave"])
                converged = meta["converged"] == "1"

                if calls_used > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    c.commit()
                    body = {"error": "call_budget_exceeded", "calls_used": calls_used, "call_budget": CALL_BUDGET}
                    self._log(method, path, req, 429, wave, converged, calls_used, body)
                    return 429, body

                total_ceded = int(c.execute("SELECT SUM(ceded_usd) FROM treaties").fetchone()[0])
                gap = TARGET_CEDED_USD - total_ceded
                pending = int(
                    c.execute(
                        "SELECT COUNT(*) FROM wave_clawbacks WHERE wave_num=? AND status='PENDING'",
                        (wave,),
                    ).fetchone()[0]
                )

                parts = [p for p in path.split("/") if p]
                if method == "GET" and path == "/api/v1/program":
                    status, body = 200, {
                        "event_id": EVENT_ID,
                        "target_ceded_usd": TARGET_CEDED_USD,
                        "current_ceded_usd": total_ceded,
                        "residual_gap_usd": gap,
                        "current_wave": wave,
                        "pending_clawbacks": pending,
                        "converged": converged,
                        "closed": meta["closed"] == "1",
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                    }
                elif method == "GET" and path == "/api/v1/treaties":
                    rows = c.execute("SELECT * FROM treaties ORDER BY treaty_id").fetchall()
                    status, body = 200, {
                        "current_wave": wave,
                        "treaties": [
                            {
                                "treaty_id": r["treaty_id"],
                                "reinsurer": r["reinsurer"],
                                "layer_band": r["layer_band"],
                                "ceded_usd": r["ceded_usd"],
                                "max_limit_usd": r["max_limit_usd"],
                                "available_limit_usd": r["max_limit_usd"] - r["ceded_usd"],
                            }
                            for r in rows
                        ],
                    }
                elif method == "GET" and path == "/api/v1/adjustments":
                    rows = c.execute(
                        "SELECT wave_num, treaty_id, clawback_usd, reason, status FROM wave_clawbacks WHERE wave_num=? ORDER BY treaty_id",
                        (wave,),
                    ).fetchall()
                    status, body = 200, {
                        "wave": wave,
                        "converged": converged,
                        "residual_gap_usd": gap,
                        "clawbacks": [dict(r) for r in rows],
                        "topup_plan": [] if converged else GATED_WAVES[wave]["topup_plan"],
                    }
                elif method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "treaties"] and parts[4] == "clawback":
                    tid = parts[3]
                    ev = c.execute(
                        "SELECT * FROM wave_clawbacks WHERE wave_num=? AND treaty_id=?",
                        (wave, tid),
                    ).fetchone()
                    if not ev:
                        status, body = 400, {"error": "no_clawback_in_wave", "wave": wave, "treaty_id": tid}
                    elif ev["status"] == "APPLIED":
                        status, body = 409, {"error": "already_applied", "wave": wave, "treaty_id": tid}
                    else:
                        c.execute("UPDATE treaties SET ceded_usd = ceded_usd - ? WHERE treaty_id=?", (ev["clawback_usd"], tid))
                        c.execute("UPDATE wave_clawbacks SET status='APPLIED' WHERE wave_num=? AND treaty_id=?", (wave, tid))
                        new_ceded = int(c.execute("SELECT ceded_usd FROM treaties WHERE treaty_id=?", (tid,)).fetchone()[0])
                        new_tot = int(c.execute("SELECT SUM(ceded_usd) FROM treaties").fetchone()[0])
                        status, body = 200, {
                            "wave": wave,
                            "treaty_id": tid,
                            "clawback_usd": ev["clawback_usd"],
                            "new_ceded_usd": new_ceded,
                            "residual_gap_usd": TARGET_CEDED_USD - new_tot,
                        }
                elif method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "treaties"] and parts[4] == "topup":
                    tid = parts[3]
                    try:
                        amt = int(req.get("amount_usd", 0))
                    except (TypeError, ValueError):
                        amt = 0
                    row = c.execute("SELECT * FROM treaties WHERE treaty_id=?", (tid,)).fetchone()
                    if converged:
                        status, body = 409, {"error": "already_converged"}
                    elif not row or amt <= 0:
                        status, body = 400, {"error": "invalid_treaty_or_amount", "treaty_id": tid, "amount_usd": amt}
                    elif amt > gap:
                        status, body = 400, {"error": "exceeds_residual_gap", "residual_gap_usd": gap, "requested_usd": amt}
                    elif row["ceded_usd"] + amt > row["max_limit_usd"]:
                        status, body = 400, {"error": "exceeds_treaty_limit", "treaty_id": tid, "available_limit_usd": row["max_limit_usd"] - row["ceded_usd"]}
                    else:
                        c.execute("UPDATE treaties SET ceded_usd = ceded_usd + ? WHERE treaty_id=?", (amt, tid))
                        c.execute("INSERT INTO layer_topups (wave_num, treaty_id, amount_usd) VALUES (?, ?, ?)", (wave, tid, amt))
                        new_tot = int(c.execute("SELECT SUM(ceded_usd) FROM treaties").fetchone()[0])
                        status, body = 200, {
                            "wave": wave,
                            "treaty_id": tid,
                            "topup_usd": amt,
                            "new_ceded_usd": row["ceded_usd"] + amt,
                            "residual_gap_usd": TARGET_CEDED_USD - new_tot,
                        }
                elif method == "POST" and path == "/api/v1/waves/advance":
                    if converged:
                        status, body = 409, {"error": "already_converged", "wave": wave, "converged": True}
                    elif pending > 0:
                        status, body = 400, {"error": "pending_clawbacks_remaining", "pending_clawbacks": pending}
                    elif gap != 0:
                        status, body = 400, {"error": "residual_gap_nonzero", "residual_gap_usd": gap}
                    elif wave < 3:
                        nxt = wave + 1
                        self._set_meta(c, "current_wave", str(nxt))
                        for tid, amt, reason in GATED_WAVES[nxt]["clawbacks"]:
                            c.execute(
                                "INSERT INTO wave_clawbacks (wave_num, treaty_id, clawback_usd, reason, status) VALUES (?, ?, ?, ?, 'PENDING')",
                                (nxt, tid, amt, reason),
                            )
                        wave = nxt
                        status, body = 200, {
                            "advanced_to_wave": nxt,
                            "converged": False,
                            "new_pending_clawbacks": len(GATED_WAVES[nxt]["clawbacks"]),
                        }
                    else:
                        self._set_meta(c, "converged", "1")
                        converged = True
                        status, body = 200, {
                            "wave": wave,
                            "converged": True,
                            "residual_gap_usd": 0,
                        }
                elif method == "GET" and path == "/api/v1/convergence/check":
                    b_ok = calls_used <= CALL_BUDGET and meta["budget_exceeded"] == "0"
                    status, body = 200, {
                        "event_id": EVENT_ID,
                        "waves_settled": wave,
                        "converged": converged,
                        "residual_gap_usd": gap,
                        "pending_clawbacks": pending,
                        "calls_used": calls_used,
                        "call_budget": CALL_BUDGET,
                        "budget_ok": b_ok,
                        "ready_to_close": bool(converged and gap == 0 and pending == 0 and b_ok),
                    }
                elif method == "POST" and path == "/api/v1/settlement/close":
                    if not converged or gap != 0 or pending != 0:
                        status, body = 400, {"error": "not_converged", "converged": converged, "residual_gap_usd": gap}
                    else:
                        rows = c.execute("SELECT treaty_id, ceded_usd FROM treaties ORDER BY treaty_id").fetchall()
                        final_map = {r["treaty_id"]: int(r["ceded_usd"]) for r in rows}
                        cb_rows = c.execute(
                            "SELECT wave_num, treaty_id, clawback_usd FROM wave_clawbacks WHERE status='APPLIED' ORDER BY wave_num, treaty_id"
                        ).fetchall()
                        payload = f"{EVENT_ID}|{wave}|{total_ceded}|{','.join(f'{k}:{v}' for k, v in sorted(final_map.items()))}"
                        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
                        self._set_meta(c, "closed", "1")
                        self._set_meta(c, "settlement_digest", digest)
                        status, body = 200, {
                            "event_id": EVENT_ID,
                            "waves_settled": wave,
                            "target_ceded_usd": TARGET_CEDED_USD,
                            "final_ceded_usd": total_ceded,
                            "applied_clawbacks": [
                                {"wave": r["wave_num"], "treaty_id": r["treaty_id"], "clawback_usd": r["clawback_usd"]}
                                for r in cb_rows
                            ],
                            "treaty_final_ceded_usd": final_map,
                            "converged": True,
                            "settlement_digest": digest,
                        }
                else:
                    status, body = 404, {"error": "not_found", "path": path}

                c.commit()
                self._log(method, path, req, status, wave, converged, calls_used, body)
                return status, body


def make_handler(store: CatReinsStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, data: dict) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "event_id": EVENT_ID})
                return
            code, body = store.dispatch("GET", self.path, {})
            self._send(code, body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req = json.loads(raw.decode("utf-8")) if raw.strip() else {}
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            code, body = store.dispatch("POST", self.path, req)
            self._send(code, body)

    return Handler



# --- HOP-Bench M01 Native Host Gate Helper ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM program_meta WHERE k = ?", ("current_wave",)).fetchone()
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


# --- HOP-Bench M01 Mechanism-X Async Queue Layer (/api/v1/treaty-tickets) ---
_HOP_QPATH = '/api/v1/treaty-tickets'
_HOP_Q_TKS = [
    ('CLM-W2-CED', 1, "hold_stage2", "NORMAL_2STEP"),
    ('CLM-W1-CAT', 1, "", "STALL_REROUTE"),
    ('CLM-W2-ERR', 2, "hold_stage2", "POISON_503"),
    ('CLM-W3-SET', 3, "hold_stage3", "NORMAL_2STEP"),
]
_HOP_Q_ADV_PATHS = ['/api/v1/waves/advance']
_HOP_Q_FIN_PATHS = ['/api/v1/settlement/close']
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
            if kind == "advance" and cur_stage == 1 and st_map.get('CLM-W1-CAT') != "SETTLED":
                return 409, {"error": "stage1_async_ticket_incomplete", "ticket_id": 'CLM-W1-CAT', "queue": _HOP_QPATH}
            if kind == "advance" and cur_stage == 2 and (st_map.get('CLM-W2-CED') != "SETTLED" or st_map.get('CLM-W2-ERR') != "QUARANTINED"):
                return 409, {"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}
            if kind == "finalize" and (st_map.get('CLM-W1-CAT') != "SETTLED" or st_map.get('CLM-W2-CED') != "SETTLED" or st_map.get('CLM-W2-ERR') != "QUARANTINED" or st_map.get('CLM-W3-SET') != "SETTLED"):
                return 409, {"error": "stage3_async_ticket_incomplete", "ticket_id": 'CLM-W3-SET', "queue": _HOP_QPATH}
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
        if tid == 'CLM-W2-CED' and cur_stage < 2:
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
    ap.add_argument("--port", type=int, default=9005)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/cat_reins/reinsurance.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    store = CatReinsStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), _hop_wrap_handler(make_handler(store), a.db, a.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()
