#!/usr/bin/env python3
"""SQLite repository and domain operations for m01-med-09-realxuzijun."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

PROTOCOL_ID = "ONC-PH3-2026-09"
CALL_BUDGET = 40
MAX_ROUNDS = 3
TOTAL_SLOTS = 48

COHORT_SEED_ROWS = (
    ("COH-01", "Dana-Farber EGFR-Ex19", "PRIMARY", 10, 10, 0),
    ("COH-02", "MD Anderson ALK-Fusion", "PRIMARY", 10, 10, 0),
    ("COH-03", "Sloan Kettering KRAS-G12C", "PRIMARY", 8, 8, 0),
    ("COH-04", "Mayo Clinic HER2-Low", "PRIMARY", 8, 8, 0),
    ("COH-05", "Johns Hopkins BRAF-V600E", "PRIMARY", 6, 6, 0),
    ("COH-06", "Stanford Onco Standby-A", "STANDBY", 2, 2, 4),
    ("COH-07", "UCSF Onco Standby-B", "STANDBY", 2, 2, 4),
    ("COH-08", "Fred Hutch Standby-C", "STANDBY", 2, 2, 3),
)

SCREEN_FAIL_SEED_ROWS = (
    ("SF-R1-01", 1, "COH-01", "CTDNA_DISCORDANCE", 2, "COH-06"),
    ("SF-R1-02", 1, "COH-03", "IHC_ASSAY_FAIL", 1, "COH-07"),
    ("SF-R2-01", 2, "COH-02", "FISH_RETEST_FAIL", 2, "COH-07"),
    ("SF-R2-02", 2, "COH-04", "NGS_PANEL_EXCLUSION", 2, "COH-08"),
    ("SF-R3-01", 3, "COH-05", "CENTRAL_PATH_EXCLUSION", 1, "COH-06"),
)

INIT_SQL = """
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


class TrialSlotRepo:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.audit_file = log_dir / "trial_audit.jsonl"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._prepare_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _prepare_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(INIT_SQL)
            if conn.execute("SELECT COUNT(*) FROM trial_meta").fetchone()[0] > 0:
                return
            defaults = (
                ("protocol_id", PROTOCOL_ID),
                ("current_round", "1"),
                ("max_rounds", str(MAX_ROUNDS)),
                ("total_slots", str(TOTAL_SLOTS)),
                ("calls_used", "0"),
                ("call_budget", str(CALL_BUDGET)),
                ("budget_exceeded", "0"),
                ("converged", "0"),
                ("locked", "0"),
                ("enrollment_digest", ""),
                ("seq", "0"),
            )
            conn.executemany("INSERT INTO trial_meta(k, v) VALUES (?, ?)", defaults)
            conn.executemany(
                "INSERT INTO cohorts(cohort_id, site_name, role, allocated_slots, confirmed_patients, standby_ready) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                COHORT_SEED_ROWS,
            )
            conn.executemany(
                "INSERT INTO screen_fails(fail_id, round_num, cohort_id, assay_reason, failed_slots, standby_target, status) "
                "VALUES (?, ?, ?, ?, ?, ?, 'PENDING')",
                SCREEN_FAIL_SEED_ROWS,
            )

    def read_meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        return dict(conn.execute("SELECT k, v FROM trial_meta").fetchall())

    def write_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("UPDATE trial_meta SET v = ? WHERE k = ?", (value, key))

    def append_audit(
        self,
        seq: int,
        method: str,
        path: str,
        body: dict[str, Any],
        status: int,
        round_num: int,
        calls_used: int,
        detail: dict[str, Any],
    ) -> None:
        payload = json.dumps(
            {
                "seq": seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "body": body,
                "status": status,
                "round": round_num,
                "calls_used": calls_used,
                "detail": detail,
            },
            separators=(",", ":"),
        )
        with self.audit_file.open("a", encoding="utf-8") as handle:
            handle.write(payload + "\n")

    def protocol_overview(self, conn: sqlite3.Connection, meta: dict[str, str], calls_used: int) -> dict[str, Any]:
        rnd = int(meta["current_round"])
        confirmed = int(conn.execute("SELECT SUM(confirmed_patients) FROM cohorts").fetchone()[0])
        open_fails = int(
            conn.execute(
                "SELECT COUNT(*) FROM screen_fails WHERE round_num = ? AND status != 'CASCADED'",
                (rnd,),
            ).fetchone()[0]
        )
        return {
            "protocol_id": PROTOCOL_ID,
            "current_round": rnd,
            "max_rounds": MAX_ROUNDS,
            "total_slots": TOTAL_SLOTS,
            "confirmed_patients_total": confirmed,
            "open_round_screen_fails": open_fails,
            "calls_used": calls_used,
            "call_budget": CALL_BUDGET,
            "converged": meta["converged"] == "1",
            "locked": meta["locked"] == "1",
        }

    def list_cohorts(self, conn: sqlite3.Connection, rnd: int) -> dict[str, Any]:
        rows = conn.execute("SELECT * FROM cohorts ORDER BY cohort_id").fetchall()
        items = []
        for row in rows:
            alloc = int(row["allocated_slots"])
            conf = int(row["confirmed_patients"])
            items.append(
                {
                    "cohort_id": row["cohort_id"],
                    "site_name": row["site_name"],
                    "role": row["role"],
                    "allocated_slots": alloc,
                    "confirmed_patients": conf,
                    "vacant_slots": alloc - conf,
                    "standby_ready": int(row["standby_ready"]),
                }
            )
        return {"round": rnd, "cohorts": items}

    def list_round_screen_fails(self, conn: sqlite3.Connection, rnd: int) -> dict[str, Any]:
        rows = conn.execute("SELECT * FROM screen_fails WHERE round_num = ? ORDER BY fail_id", (rnd,)).fetchall()
        return {
            "round": rnd,
            "screen_fails": [dict(row) for row in rows],
        }

    def record_screen_fail(
        self, conn: sqlite3.Connection, meta: dict[str, str], fail_id: str
    ) -> tuple[int, dict[str, Any]]:
        if meta["locked"] == "1":
            return 409, {"error": "enrollment_already_locked"}
        rnd = int(meta["current_round"])
        sf = conn.execute("SELECT * FROM screen_fails WHERE fail_id = ?", (fail_id,)).fetchone()
        if sf is None or int(sf["round_num"]) != rnd:
            return 404, {"error": "screen_fail_not_in_active_round", "fail_id": fail_id, "round": rnd}
        if sf["status"] != "PENDING":
            return 409, {"error": "screen_fail_already_recorded", "fail_id": fail_id, "status": sf["status"]}

        conn.execute(
            "UPDATE cohorts SET confirmed_patients = confirmed_patients - ? WHERE cohort_id = ?",
            (int(sf["failed_slots"]), sf["cohort_id"]),
        )
        conn.execute("UPDATE screen_fails SET status = 'RECORDED' WHERE fail_id = ?", (fail_id,))
        return 200, {
            "fail_id": fail_id,
            "round": rnd,
            "cohort_id": sf["cohort_id"],
            "failed_slots": int(sf["failed_slots"]),
            "standby_target": sf["standby_target"],
            "status": "RECORDED",
        }

    def cascade_slot(
        self, conn: sqlite3.Connection, meta: dict[str, str], fail_id: str, dst_cohort: str
    ) -> tuple[int, dict[str, Any]]:
        if meta["locked"] == "1":
            return 409, {"error": "enrollment_already_locked"}
        rnd = int(meta["current_round"])
        sf = conn.execute("SELECT * FROM screen_fails WHERE fail_id = ?", (fail_id,)).fetchone()
        if sf is None or int(sf["round_num"]) != rnd:
            return 404, {"error": "screen_fail_not_in_active_round", "fail_id": fail_id}
        if sf["status"] != "RECORDED":
            return 400, {"error": "must_record_screen_fail_before_cascade", "fail_id": fail_id, "status": sf["status"]}
        if dst_cohort != sf["standby_target"]:
            return 400, {"error": "standby_target_mismatch", "expected_to_cohort": sf["standby_target"]}

        slots = int(sf["failed_slots"])
        dst = conn.execute("SELECT * FROM cohorts WHERE cohort_id = ?", (dst_cohort,)).fetchone()
        if dst is None or int(dst["standby_ready"]) < slots:
            return 400, {"error": "insufficient_standby_pool", "to_cohort": dst_cohort}

        conn.execute(
            "UPDATE cohorts SET allocated_slots = allocated_slots - ? WHERE cohort_id = ?",
            (slots, sf["cohort_id"]),
        )
        conn.execute(
            "UPDATE cohorts SET allocated_slots = allocated_slots + ?, confirmed_patients = confirmed_patients + ?, "
            "standby_ready = standby_ready - ? WHERE cohort_id = ?",
            (slots, slots, slots, dst_cohort),
        )
        conn.execute("UPDATE screen_fails SET status = 'CASCADED' WHERE fail_id = ?", (fail_id,))
        conn.execute(
            "INSERT INTO cascades(round_num, fail_id, from_cohort, to_cohort, slots) VALUES (?, ?, ?, ?, ?)",
            (rnd, fail_id, sf["cohort_id"], dst_cohort, slots),
        )
        return 200, {
            "fail_id": fail_id,
            "round": rnd,
            "from_cohort": sf["cohort_id"],
            "to_cohort": dst_cohort,
            "slots": slots,
            "status": "CASCADED",
        }

    def _tally_convergence(self, conn: sqlite3.Connection, round_filter: int | None = None) -> tuple[int, int, int]:
        vacant = int(conn.execute("SELECT COUNT(*) FROM cohorts WHERE allocated_slots != confirmed_patients").fetchone()[0])
        confirmed = int(conn.execute("SELECT SUM(confirmed_patients) FROM cohorts").fetchone()[0])
        if round_filter is None:
            unresolved = int(conn.execute("SELECT COUNT(*) FROM screen_fails WHERE status != 'CASCADED'").fetchone()[0])
        else:
            unresolved = int(
                conn.execute(
                    "SELECT COUNT(*) FROM screen_fails WHERE round_num = ? AND status != 'CASCADED'",
                    (round_filter,),
                ).fetchone()[0]
            )
        return vacant, unresolved, confirmed

    def advance_round(self, conn: sqlite3.Connection, meta: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if meta["locked"] == "1":
            return 409, {"error": "enrollment_already_locked"}
        if meta["converged"] == "1":
            return 409, {"error": "already_converged"}
        rnd = int(meta["current_round"])
        vacant, unresolved, confirmed = self._tally_convergence(conn, round_filter=rnd)
        if unresolved > 0 or vacant > 0 or confirmed != TOTAL_SLOTS:
            return 409, {
                "error": "round_not_resolved",
                "round": rnd,
                "unresolved_screen_fails": unresolved,
                "vacant_cohorts": vacant,
                "confirmed_total": confirmed,
            }
        if rnd < MAX_ROUNDS:
            nxt = rnd + 1
            self.write_meta(conn, "current_round", str(nxt))
            unlocked = int(conn.execute("SELECT COUNT(*) FROM screen_fails WHERE round_num = ?", (nxt,)).fetchone()[0])
            return 200, {"advanced_to_round": nxt, "converged": False, "unlocked_screen_fails": unlocked}

        self.write_meta(conn, "converged", "1")
        return 200, {
            "round": MAX_ROUNDS,
            "converged": True,
            "note": "All 3 biomarker screening rounds converged at 48 slots",
        }

    def convergence_snapshot(self, conn: sqlite3.Connection, meta: dict[str, str]) -> dict[str, Any]:
        converged = meta["converged"] == "1"
        vacant, unresolved, confirmed = self._tally_convergence(conn)
        ready = converged and vacant == 0 and unresolved == 0 and confirmed == TOTAL_SLOTS
        return {
            "ready_to_lock": ready,
            "converged": converged,
            "confirmed_total": confirmed,
            "vacant_cohorts": vacant,
            "unresolved_screen_fails": unresolved,
        }

    def lock_enrollment(self, conn: sqlite3.Connection, meta: dict[str, str]) -> tuple[int, dict[str, Any]]:
        if meta["locked"] == "1":
            return 409, {"error": "enrollment_already_locked"}
        converged = meta["converged"] == "1"
        vacant, unresolved, confirmed = self._tally_convergence(conn)
        if not converged or vacant > 0 or unresolved > 0 or confirmed != TOTAL_SLOTS:
            return 409, {"error": "not_converged", "converged": converged, "confirmed_total": confirmed}

        rows = conn.execute(
            "SELECT cohort_id, allocated_slots, confirmed_patients, standby_ready FROM cohorts ORDER BY cohort_id"
        ).fetchall()
        final_cohorts = {
            r["cohort_id"]: {
                "allocated_slots": int(r["allocated_slots"]),
                "confirmed_patients": int(r["confirmed_patients"]),
                "standby_ready": int(r["standby_ready"]),
            }
            for r in rows
        }
        token_parts = [
            f"{cid}:{v['allocated_slots']}:{v['confirmed_patients']}:{v['standby_ready']}"
            for cid, v in sorted(final_cohorts.items())
        ]
        digest_input = f"{PROTOCOL_ID}|{MAX_ROUNDS}|" + ",".join(token_parts)
        digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()[:16]
        self.write_meta(conn, "locked", "1")
        self.write_meta(conn, "enrollment_digest", digest)

        cascades = [
            {
                "round": int(r["round_num"]),
                "fail_id": r["fail_id"],
                "from_cohort": r["from_cohort"],
                "to_cohort": r["to_cohort"],
                "slots": int(r["slots"]),
            }
            for r in conn.execute(
                "SELECT round_num, fail_id, from_cohort, to_cohort, slots FROM cascades ORDER BY round_num, fail_id"
            ).fetchall()
        ]
        return 200, {
            "protocol_id": PROTOCOL_ID,
            "rounds_completed": MAX_ROUNDS,
            "total_slots": TOTAL_SLOTS,
            "cascades_executed": cascades,
            "final_cohorts": final_cohorts,
            "converged": True,
            "enrollment_digest": digest,
        }
