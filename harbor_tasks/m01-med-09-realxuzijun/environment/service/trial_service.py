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
CALL_BUDGET = 40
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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9009)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/trial_slot/trial_slots.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    state = TrialState(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(state))
    srv.serve_forever()


if __name__ == "__main__":
    main()
