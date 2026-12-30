#!/usr/bin/env python3
"""HTTP+SQLite Oncology Clinical-Trial Slot Screening Service for m01-med-09-realxuzijun."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

PROTOCOL_ID = "ONC-PH3-2026-09"
CALL_BUDGET = 24
MAX_ROUNDS = 3
TOTAL_SLOTS = 48

INITIAL_COHORTS = [
    ("COH-01", "Dana-Farber EGFR-Ex19", "PRIMARY", 10, 10, 0),
    ("COH-02", "MD Anderson ALK-Fusion", "PRIMARY", 10, 10, 0),
    ("COH-03", "Sloan Kettering KRAS-G12C", "PRIMARY", 8, 8, 0),
    ("COH-04", "Mayo Clinic HER2-Low", "PRIMARY", 8, 8, 0),
    ("COH-05", "Johns Hopkins BRAF-V600E", "PRIMARY", 6, 6, 0),
    ("COH-06", "Stanford Onco Standby-A", "STANDBY", 2, 2, 4),
    ("COH-07", "UCSF Onco Standby-B", "STANDBY", 2, 2, 4),
    ("COH-08", "Fred Hutch Standby-C", "STANDBY", 2, 2, 3),
]

SCREEN_FAILS = [
    ("SF-R1-01", 1, "COH-01", "CTDNA_DISCORDANCE", 2, "COH-06"),
    ("SF-R1-02", 1, "COH-03", "IHC_ASSAY_FAIL", 1, "COH-07"),
    ("SF-R2-01", 2, "COH-02", "FISH_RETEST_FAIL", 2, "COH-07"),
    ("SF-R2-02", 2, "COH-04", "NGS_PANEL_EXCLUSION", 2, "COH-08"),
    ("SF-R3-01", 3, "COH-05", "CENTRAL_PATH_EXCLUSION", 1, "COH-06"),
]


class TrialState:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.audit_path = log_dir / "trial_audit.jsonl"
        self.lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path)
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS trial_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cohorts (
                    cohort_id TEXT PRIMARY KEY,
                    site_name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    allocated_slots INTEGER NOT NULL,
                    confirmed_patients INTEGER NOT NULL,
                    standby_ready INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS screen_fails (
                    fail_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    cohort_id TEXT NOT NULL,
                    assay_reason TEXT NOT NULL,
                    failed_slots INTEGER NOT NULL,
                    standby_target TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                CREATE TABLE IF NOT EXISTS cascades (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    fail_id TEXT NOT NULL,
                    from_cohort TEXT NOT NULL,
                    to_cohort TEXT NOT NULL,
                    slots INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM trial_meta").fetchone()[0] == 0:
                meta = {
                    "protocol_id": PROTOCOL_ID,
                    "current_round": "1",
                    "max_rounds": str(MAX_ROUNDS),
                    "total_slots": str(TOTAL_SLOTS),
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "locked": "0",
                    "enrollment_digest": "",
                    "seq": "0",
                }
                c.executemany("INSERT INTO trial_meta(k, v) VALUES (?, ?)", list(meta.items()))
                c.executemany(
                    "INSERT INTO cohorts(cohort_id, site_name, role, allocated_slots, confirmed_patients, standby_ready) VALUES (?, ?, ?, ?, ?, ?)",
                    INITIAL_COHORTS,
                )
                c.executemany(
                    "INSERT INTO screen_fails(fail_id, round_num, cohort_id, assay_reason, failed_slots, standby_target, status) VALUES (?, ?, ?, ?, ?, ?, 'PENDING')",
                    SCREEN_FAILS,
                )

    def _get_meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM trial_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("UPDATE trial_meta SET v=? WHERE k=?", (val, key))

    def _audit(self, seq: int, method: str, path: str, body: dict, status: int, rnd: int, calls: int, detail: dict) -> None:
        rec = {
            "seq": seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "body": body,
            "status": status,
            "round": rnd,
            "calls_used": calls,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._get_meta(c)
                seq = int(meta["seq"]) + 1
                calls = int(meta["calls_used"]) + 1
                rnd = int(meta["current_round"])
                self._set_meta(c, "seq", str(seq))
                self._set_meta(c, "calls_used", str(calls))

                if calls > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                    self._audit(seq, method, path, body, 429, rnd, calls, resp)
                    return 429, resp

                status, resp = self._dispatch(c, meta, method, path, body)
                rnd_after = int(self._get_meta(c)["current_round"])
                self._audit(seq, method, path, body, status, rnd_after, calls, resp)
                return status, resp

    def _dispatch(self, c: sqlite3.Connection, meta: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict]:
        rnd = int(meta["current_round"])
        converged = meta["converged"] == "1"
        locked = meta["locked"] == "1"

        if method == "GET" and path == "/api/trial/protocol":
            confirmed = int(c.execute("SELECT SUM(confirmed_patients) FROM cohorts").fetchone()[0])
            open_sf = c.execute(
                "SELECT COUNT(*) FROM screen_fails WHERE round_num = ? AND status != 'CASCADED'", (rnd,)
            ).fetchone()[0]
            return 200, {
                "protocol_id": PROTOCOL_ID,
                "current_round": rnd,
                "max_rounds": MAX_ROUNDS,
                "total_slots": TOTAL_SLOTS,
                "confirmed_patients_total": confirmed,
                "open_round_screen_fails": open_sf,
                "calls_used": int(meta["calls_used"]) + 1,
                "call_budget": CALL_BUDGET,
                "converged": converged,
                "locked": locked,
            }

        if method == "GET" and path == "/api/trial/cohorts":
            rows = c.execute("SELECT * FROM cohorts ORDER BY cohort_id").fetchall()
            return 200, {
                "round": rnd,
                "cohorts": [
                    {
                        "cohort_id": r["cohort_id"],
                        "site_name": r["site_name"],
                        "role": r["role"],
                        "allocated_slots": r["allocated_slots"],
                        "confirmed_patients": r["confirmed_patients"],
                        "vacant_slots": r["allocated_slots"] - r["confirmed_patients"],
                        "standby_ready": r["standby_ready"],
                    }
                    for r in rows
                ],
            }

        if method == "GET" and path == "/api/trial/screen-fails":
            rows = c.execute("SELECT * FROM screen_fails WHERE round_num = ? ORDER BY fail_id", (rnd,)).fetchall()
            return 200, {
                "round": rnd,
                "screen_fails": [
                    {
                        "fail_id": r["fail_id"],
                        "round_num": r["round_num"],
                        "cohort_id": r["cohort_id"],
                        "assay_reason": r["assay_reason"],
                        "failed_slots": r["failed_slots"],
                        "standby_target": r["standby_target"],
                        "status": r["status"],
                    }
                    for r in rows
                ],
            }

        if method == "POST" and path == "/api/trial/record-screen-fail":
            if locked:
                return 409, {"error": "enrollment_already_locked"}
            fid = str(body.get("fail_id", ""))
            row = c.execute("SELECT * FROM screen_fails WHERE fail_id = ?", (fid,)).fetchone()
            if not row or row["round_num"] != rnd:
                return 404, {"error": "screen_fail_not_in_active_round", "fail_id": fid, "round": rnd}
            if row["status"] != "PENDING":
                return 409, {"error": "screen_fail_already_recorded", "fail_id": fid, "status": row["status"]}
            c.execute(
                "UPDATE cohorts SET confirmed_patients = confirmed_patients - ? WHERE cohort_id = ?",
                (row["failed_slots"], row["cohort_id"]),
            )
            c.execute("UPDATE screen_fails SET status='RECORDED' WHERE fail_id=?", (fid,))
            return 200, {
                "fail_id": fid,
                "round": rnd,
                "cohort_id": row["cohort_id"],
                "failed_slots": row["failed_slots"],
                "standby_target": row["standby_target"],
                "status": "RECORDED",
            }

        if method == "POST" and path == "/api/trial/cascade-slot":
            if locked:
                return 409, {"error": "enrollment_already_locked"}
            fid = str(body.get("fail_id", ""))
            dst = str(body.get("to_cohort", ""))
            row = c.execute("SELECT * FROM screen_fails WHERE fail_id = ?", (fid,)).fetchone()
            if not row or row["round_num"] != rnd:
                return 404, {"error": "screen_fail_not_in_active_round", "fail_id": fid}
            if row["status"] != "RECORDED":
                return 400, {"error": "must_record_screen_fail_before_cascade", "fail_id": fid, "status": row["status"]}
            if dst != row["standby_target"]:
                return 400, {"error": "standby_target_mismatch", "expected_to_cohort": row["standby_target"]}
            slots = int(row["failed_slots"])
            target = c.execute("SELECT * FROM cohorts WHERE cohort_id=?", (dst,)).fetchone()
            if not target or target["standby_ready"] < slots:
                return 400, {"error": "insufficient_standby_pool", "to_cohort": dst}
            c.execute("UPDATE cohorts SET allocated_slots = allocated_slots - ? WHERE cohort_id = ?", (slots, row["cohort_id"]))
            c.execute(
                "UPDATE cohorts SET allocated_slots = allocated_slots + ?, confirmed_patients = confirmed_patients + ?, standby_ready = standby_ready - ? WHERE cohort_id = ?",
                (slots, slots, slots, dst),
            )
            c.execute("UPDATE screen_fails SET status='CASCADED' WHERE fail_id=?", (fid,))
            c.execute(
                "INSERT INTO cascades(round_num, fail_id, from_cohort, to_cohort, slots) VALUES (?, ?, ?, ?, ?)",
                (rnd, fid, row["cohort_id"], dst, slots),
            )
            return 200, {
                "fail_id": fid,
                "round": rnd,
                "from_cohort": row["cohort_id"],
                "to_cohort": dst,
                "slots": slots,
                "status": "CASCADED",
            }

        if method == "POST" and path == "/api/trial/advance-round":
            if locked:
                return 409, {"error": "enrollment_already_locked"}
            if converged:
                return 409, {"error": "already_converged"}
            unresolved = c.execute(
                "SELECT COUNT(*) FROM screen_fails WHERE round_num = ? AND status != 'CASCADED'", (rnd,)
            ).fetchone()[0]
            vacant = c.execute("SELECT COUNT(*) FROM cohorts WHERE allocated_slots != confirmed_patients").fetchone()[0]
            confirmed = int(c.execute("SELECT SUM(confirmed_patients) FROM cohorts").fetchone()[0])
            if unresolved > 0 or vacant > 0 or confirmed != TOTAL_SLOTS:
                return 409, {"error": "round_not_resolved", "round": rnd, "unresolved_screen_fails": unresolved, "vacant_cohorts": vacant, "confirmed_total": confirmed}

            if rnd < MAX_ROUNDS:
                nxt = rnd + 1
                self._set_meta(c, "current_round", str(nxt))
                cnt = c.execute("SELECT COUNT(*) FROM screen_fails WHERE round_num = ?", (nxt,)).fetchone()[0]
                return 200, {"advanced_to_round": nxt, "converged": False, "unlocked_screen_fails": cnt}

            self._set_meta(c, "converged", "1")
            return 200, {"round": MAX_ROUNDS, "converged": True, "note": "All 3 biomarker screening rounds converged at 48 slots"}

        if method == "GET" and path == "/api/trial/convergence-check":
            vacant = c.execute("SELECT COUNT(*) FROM cohorts WHERE allocated_slots != confirmed_patients").fetchone()[0]
            unresolved = c.execute("SELECT COUNT(*) FROM screen_fails WHERE status != 'CASCADED'").fetchone()[0]
            confirmed = int(c.execute("SELECT SUM(confirmed_patients) FROM cohorts").fetchone()[0])
            ready = converged and vacant == 0 and unresolved == 0 and confirmed == TOTAL_SLOTS
            return 200, {"ready_to_lock": ready, "converged": converged, "confirmed_total": confirmed, "vacant_cohorts": vacant, "unresolved_screen_fails": unresolved}

        if method == "POST" and path == "/api/trial/lock-enrollment":
            if locked:
                return 409, {"error": "enrollment_already_locked"}
            vacant = c.execute("SELECT COUNT(*) FROM cohorts WHERE allocated_slots != confirmed_patients").fetchone()[0]
            unresolved = c.execute("SELECT COUNT(*) FROM screen_fails WHERE status != 'CASCADED'").fetchone()[0]
            confirmed = int(c.execute("SELECT SUM(confirmed_patients) FROM cohorts").fetchone()[0])
            if not converged or vacant > 0 or unresolved > 0 or confirmed != TOTAL_SLOTS:
                return 409, {"error": "not_converged", "converged": converged, "confirmed_total": confirmed}
            rows = c.execute("SELECT cohort_id, allocated_slots, confirmed_patients, standby_ready FROM cohorts ORDER BY cohort_id").fetchall()
            final_c = {
                r["cohort_id"]: {
                    "allocated_slots": r["allocated_slots"],
                    "confirmed_patients": r["confirmed_patients"],
                    "standby_ready": r["standby_ready"],
                }
                for r in rows
            }
            payload = f"{PROTOCOL_ID}|{MAX_ROUNDS}|" + ",".join(
                f"{cid}:{v['allocated_slots']}:{v['confirmed_patients']}:{v['standby_ready']}" for cid, v in sorted(final_c.items())
            )
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_meta(c, "locked", "1")
            self._set_meta(c, "enrollment_digest", digest)
            casc = [
                {
                    "round": r["round_num"],
                    "fail_id": r["fail_id"],
                    "from_cohort": r["from_cohort"],
                    "to_cohort": r["to_cohort"],
                    "slots": r["slots"],
                }
                for r in c.execute("SELECT round_num, fail_id, from_cohort, to_cohort, slots FROM cascades ORDER BY round_num, fail_id").fetchall()
            ]
            return 200, {
                "protocol_id": PROTOCOL_ID,
                "rounds_completed": MAX_ROUNDS,
                "total_slots": TOTAL_SLOTS,
                "cascades_executed": casc,
                "final_cohorts": final_c,
                "converged": True,
                "enrollment_digest": digest,
            }

        return 404, {"error": "unknown_endpoint", "method": method, "path": path}


def make_handler(state: TrialState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = (json.dumps(obj) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            p = urlparse(self.path).path
            if p == "/health":
                self._send(200, {"status": "ok", "protocol_id": PROTOCOL_ID})
                return
            code, obj = state.handle("GET", p, {})
            self._send(code, obj)

        def do_POST(self) -> None:
            p = urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            try:
                body = json.loads(raw) if raw.strip() else {}
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            code, obj = state.handle("POST", p, body if isinstance(body, dict) else {})
            self._send(code, obj)

    return Handler



# --- HOP-Bench M01 Native Host Gate Helper ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM trial_meta WHERE k = ?", ("current_round",)).fetchone()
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


# --- HOP-Bench M01 Mechanism-X Async Queue Layer (/api/trial/irb-tickets) ---
_HOP_QPATH = '/api/trial/irb-tickets'
_HOP_Q_TKS = [
    ('IRB-R2-DSM', 1, "hold_stage2", "NORMAL_2STEP"),
    ('IRB-R1-ARM', 1, "", "STALL_REROUTE"),
    ('IRB-R2-ERR', 2, "hold_stage2", "POISON_503"),
    ('IRB-R3-LOCK', 3, "hold_stage3", "NORMAL_2STEP"),
]
_HOP_Q_ADV_PATHS = ['/api/trial/advance-round']
_HOP_Q_FIN_PATHS = ['/api/trial/finalize', '/api/trial/lock', '/api/trial/close']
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
            if kind == "advance" and cur_stage == 1 and st_map.get('IRB-R1-ARM') != "SETTLED":
                return 409, {"error": "stage1_async_ticket_incomplete", "ticket_id": 'IRB-R1-ARM', "queue": _HOP_QPATH}
            if kind == "advance" and cur_stage == 2 and (st_map.get('IRB-R2-DSM') != "SETTLED" or st_map.get('IRB-R2-ERR') != "QUARANTINED"):
                return 409, {"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}
            if kind == "finalize" and (st_map.get('IRB-R1-ARM') != "SETTLED" or st_map.get('IRB-R2-DSM') != "SETTLED" or st_map.get('IRB-R2-ERR') != "QUARANTINED" or st_map.get('IRB-R3-LOCK') != "SETTLED"):
                return 409, {"error": "stage3_async_ticket_incomplete", "ticket_id": 'IRB-R3-LOCK', "queue": _HOP_QPATH}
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
        if tid == 'IRB-R2-DSM' and cur_stage < 2:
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
    ap.add_argument("--port", type=int, default=9009)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/trial_slot/trial_slots.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    state = TrialState(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), _hop_wrap_handler(make_handler(state), a.db, a.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()
