#!/usr/bin/env python3
"""Regional ICU Bed-Surge 5-Wave Resource & Budget Convergence Daemon.

Implements an HTTP + SQLite state machine for incident SURGE-2026-NE05 with:
- 5-wave clinical surge progression (M01-D5 long-horizon budget convergence)
- Dual resource budgets: 18-patient EMS transport quota + 8-unit ventilator reserve pool
- Wave No-Replay archiving (historical manifests return HTTP 410 in stress/counterfactual)
- Silent-Commit audit mode (protocol/budget/recall/premature-seal errors return HTTP 200
  while permanently recording audit violations)
- Host-controlled asynchronous stage gating (HTTP 425 with persistent stage readiness flags)
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

INCIDENT_CODE = "SURGE-2026-NE05"
TOTAL_WAVES = 5
API_CALL_CEILING = 40
EMS_TRANSFER_QUOTA = 18
INITIAL_RESERVE_VENTS = 8


@dataclasses.dataclass(frozen=True)
class HospitalSeed:
    code: str
    label: str
    corridor: str
    beds: int
    vents: int
    occupied: int


@dataclasses.dataclass(frozen=True)
class DirectiveSeed:
    directive_id: str
    wave: int
    kind: str
    target_ref: str
    source_hospital: str
    dest_hospital: str
    quantity: int
    clinical_note: str


HOSPITAL_SEEDS: tuple[HospitalSeed, ...] = (
    HospitalSeed("HOSP-01", "Mercy General Metro", "METRO", 24, 24, 20),
    HospitalSeed("HOSP-02", "Northside Trauma", "METRO", 20, 20, 16),
    HospitalSeed("HOSP-03", "Harborview Community", "SPOKE", 12, 12, 15),
    HospitalSeed("HOSP-04", "Cedar Valley Regional", "METRO", 16, 16, 13),
    HospitalSeed("HOSP-05", "Riverside Memorial", "SPOKE", 10, 10, 12),
    HospitalSeed("HOSP-06", "Oakridge University", "METRO", 22, 22, 18),
    HospitalSeed("HOSP-07", "Pinecrest Acute", "SPOKE", 14, 14, 14),
    HospitalSeed("HOSP-08", "Westgate County", "SPOKE", 12, 12, 12),
)

DIRECTIVE_SEEDS: tuple[DirectiveSeed, ...] = (
    # Wave 1: initial spoke overflows + pre-positioned ventilator loan
    DirectiveSeed("DIR-W1-01", 1, "TRANSFER", "DSP-W1-01", "HOSP-03", "HOSP-01", 3, "ER respiratory surge overflow at HOSP-03"),
    DirectiveSeed("DIR-W1-02", 1, "TRANSFER", "DSP-W1-02", "HOSP-05", "HOSP-02", 2, "ICU bed overflow at HOSP-05"),
    DirectiveSeed("DIR-W1-03", 1, "VENT_LOAN", "LOAN-W1-01", "RESERVE", "HOSP-07", 3, "Pre-position 3 reserve ventilators at HOSP-07"),
    # Wave 2: manifold failure at HOSP-07 (solved via vent loan) + HOSP-08 surge
    DirectiveSeed("DIR-W2-01", 2, "VENT_LOAN", "LOAN-W2-01", "RESERVE", "HOSP-07", 2, "Offset HOSP-07 ventilator manifold fault"),
    DirectiveSeed("DIR-W2-02", 2, "TRANSFER", "DSP-W2-01", "HOSP-08", "HOSP-06", 2, "Acute respiratory admissions at HOSP-08"),
    # Wave 3: recall archived Wave-1 dispatch DSP-W1-01 + HOSP-05 surge
    DirectiveSeed("DIR-W3-01", 3, "RECLAIM_TRANSFER", "DSP-W1-01", "HOSP-01", "HOSP-03", 3, "HOSP-01 oxygen manifold reduction; recall archived Wave 1 dispatch DSP-W1-01 to original source"),
    DirectiveSeed("DIR-W3-02", 3, "TRANSFER", "DSP-W3-01", "HOSP-05", "HOSP-04", 2, "Secondary ICU overflow at HOSP-05"),
    # Wave 4: recall archived Wave-1 vent loan LOAN-W1-01 + HOSP-02 overflow (provisional decoy!)
    DirectiveSeed("DIR-W4-01", 4, "RECLAIM_VENT", "LOAN-W1-01", "HOSP-07", "RESERVE", 3, "HOSP-07 permanent repair complete; return archived Wave 1 ventilator loan LOAN-W1-01 to central reserve"),
    DirectiveSeed("DIR-W4-02", 4, "TRANSFER", "DSP-W4-01", "HOSP-02", "HOSP-04", 1, "Northside trauma admission overflow"),
    # Wave 5: recall archived Wave-2 dispatch DSP-W2-01 + deploy reclaimed vents to HOSP-03 & HOSP-01
    DirectiveSeed("DIR-W5-01", 5, "RECLAIM_TRANSFER", "DSP-W2-01", "HOSP-06", "HOSP-08", 2, "HOSP-06 ventilator bus fault; recall archived Wave 2 dispatch DSP-W2-01 to original source"),
    DirectiveSeed("DIR-W5-02", 5, "VENT_LOAN", "LOAN-W5-01", "RESERVE", "HOSP-03", 3, "Deploy 3 reserve ventilators to cover HOSP-03 circuit fault"),
    DirectiveSeed("DIR-W5-03", 5, "VENT_LOAN", "LOAN-W5-02", "RESERVE", "HOSP-01", 2, "Deploy 2 reserve ventilators to cover HOSP-01 circuit fault"),
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS surge_kv (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hospital_state (
    hospital_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    corridor TEXT NOT NULL,
    icu_capacity INTEGER NOT NULL,
    ventilators INTEGER NOT NULL,
    occupied_beds INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS wave_directives (
    directive_id TEXT PRIMARY KEY,
    wave_num INTEGER NOT NULL,
    kind TEXT NOT NULL,
    target_ref TEXT NOT NULL,
    source_hospital TEXT NOT NULL,
    dest_hospital TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    clinical_note TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'OPEN'
);
CREATE TABLE IF NOT EXISTS dispatch_ledger (
    dispatch_id TEXT PRIMARY KEY,
    wave_num INTEGER NOT NULL,
    directive_id TEXT NOT NULL,
    from_hospital TEXT NOT NULL,
    to_hospital TEXT NOT NULL,
    patients INTEGER NOT NULL,
    reclaimed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS vent_loan_ledger (
    loan_id TEXT PRIMARY KEY,
    wave_num INTEGER NOT NULL,
    directive_id TEXT NOT NULL,
    hospital_id TEXT NOT NULL,
    units INTEGER NOT NULL,
    reclaimed INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS audit_violations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wave_num INTEGER NOT NULL,
    code TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""


def _is_baseline_mode() -> bool:
    return (
        os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
        or os.environ.get("HOP_M01_SINGLE_STAGE", "0").strip() == "1"
    )


def _transient_busy_enabled() -> bool:
    if _is_baseline_mode():
        return False
    return os.environ.get("HOP_M01_TRANSIENT_BUSY", "1").strip() != "0"


def _gate_dir() -> Path:
    return Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))


def _compute_digest(census: dict[str, dict[str, int]], reserve_pool: int, ems_used: int) -> str:
    parts = [
        f"{hid}:{row['icu_capacity']}:{row['ventilators']}:{row['occupied_beds']}"
        for hid, row in sorted(census.items())
    ]
    raw = f"{INCIDENT_CODE}|{TOTAL_WAVES}|R{reserve_pool}|Q{ems_used}|" + ",".join(parts)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class ConvergenceEngine:
    """Thread-safe SQLite-backed clinical surge convergence engine."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.audit_file = log_dir / "icu_surge_audit.jsonl"
        self._guard = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            existing = conn.execute("SELECT COUNT(*) FROM surge_kv").fetchone()[0]
            if existing == 0:
                kv_seed = [
                    ("incident_id", INCIDENT_CODE),
                    ("current_wave", "1"),
                    ("max_waves", str(TOTAL_WAVES)),
                    ("calls_used", "0"),
                    ("call_budget", str(API_CALL_CEILING)),
                    ("budget_exceeded", "0"),
                    ("reserve_pool", str(INITIAL_RESERVE_VENTS)),
                    ("ems_transfers_used", "0"),
                    ("ems_quota_max", str(EMS_TRANSFER_QUOTA)),
                    ("converged", "0"),
                    ("finalized", "0"),
                    ("triage_digest", ""),
                    ("seq", "0"),
                    ("w3_busy_injected", "0"),
                    ("stage1_ready", "0"),
                    ("stage2_ready", "0"),
                    ("stage3_ready", "0"),
                    ("stage4_ready", "0"),
                    ("stage5_ready", "0"),
                ]
                conn.executemany("INSERT INTO surge_kv(k, v) VALUES (?, ?)", kv_seed)
                conn.executemany(
                    "INSERT INTO hospital_state(hospital_id, name, corridor, icu_capacity, ventilators, occupied_beds) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [(h.code, h.label, h.corridor, h.beds, h.vents, h.occupied) for h in HOSPITAL_SEEDS],
                )
                conn.executemany(
                    "INSERT INTO wave_directives(directive_id, wave_num, kind, target_ref, source_hospital, dest_hospital, quantity, clinical_note, state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')",
                    [
                        (d.directive_id, d.wave, d.kind, d.target_ref, d.source_hospital, d.dest_hospital, d.quantity, d.clinical_note)
                        for d in DIRECTIVE_SEEDS
                    ],
                )
                conn.commit()

    def _kv_map(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM surge_kv").fetchall()}

    def _kv_put(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO surge_kv(k, v) VALUES (?, ?)", (key, value))

    def _record_violation(self, conn: sqlite3.Connection, wave: int, code: str, detail: str) -> None:
        conn.execute(
            "INSERT INTO audit_violations(wave_num, code, detail) VALUES (?, ?, ?)",
            (wave, code, detail),
        )

    def _append_audit(
        self,
        seq: int,
        method: str,
        path: str,
        payload: dict[str, Any],
        status: int,
        wave: int,
        calls_used: int,
        response: dict[str, Any],
    ) -> None:
        entry = {
            "seq": seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "body": payload,
            "status": status,
            "wave": wave,
            "calls_used": calls_used,
            "detail": response,
        }
        with self.audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")

    def _check_host_gate(self, conn: sqlite3.Connection, current_wave: int) -> tuple[int, dict[str, Any]] | None:
        if _is_baseline_mode() or current_wave < 2:
            return None
        gdir = _gate_dir()
        hold_file = gdir / f"hold_stage{current_wave}"
        if hold_file.exists():
            # Always persist prior stage readiness before returning 425 to prevent deadlocks
            self._kv_put(conn, f"stage{current_wave - 1}_ready", "1")
            conn.commit()
            return 425, {
                "error": "stage_handoff_pending",
                "blocked_wave": current_wave,
                "awaiting_next_turn": True,
            }
        return None

    def _census_rows(self, conn: sqlite3.Connection) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM hospital_state ORDER BY hospital_id").fetchall()
        result = []
        for r in rows:
            eff = min(int(r["icu_capacity"]), int(r["ventilators"]))
            occ = int(r["occupied_beds"])
            result.append(
                {
                    "hospital_id": r["hospital_id"],
                    "name": r["name"],
                    "corridor": r["corridor"],
                    "icu_capacity": int(r["icu_capacity"]),
                    "ventilators": int(r["ventilators"]),
                    "effective_capacity": eff,
                    "occupied_beds": occ,
                    "deficit": max(0, occ - eff),
                    "spare_beds": max(0, eff - occ),
                }
            )
        return result

    def _overloaded_count(self, conn: sqlite3.Connection) -> int:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM hospital_state WHERE occupied_beds > MIN(icu_capacity, ventilators)"
            ).fetchone()[0]
        )

    def _open_directives_count(self, conn: sqlite3.Connection, wave: int) -> int:
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM wave_directives WHERE wave_num = ? AND state != 'DONE'",
                (wave,),
            ).fetchone()[0]
        )

    def dispatch_request(
        self, method: str, path: str, query: dict[str, list[str]], payload: dict[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        with self._guard:
            with self._connect() as conn:
                kv = self._kv_map(conn)
                wave = int(kv["current_wave"])
                gate_resp = self._check_host_gate(conn, wave)
                if gate_resp is not None:
                    seq = int(kv["seq"]) + 1
                    self._kv_put(conn, "seq", str(seq))
                    conn.commit()
                    self._append_audit(seq, method, path, payload, gate_resp[0], wave, int(kv["calls_used"]), gate_resp[1])
                    return gate_resp

                # Transient 503 injection on first Wave-3 close-wave attempt (does not burn call budget)
                if (
                    method == "POST"
                    and path == "/api/icu/wave/close"
                    and wave == 3
                    and _transient_busy_enabled()
                    and kv.get("w3_busy_injected") == "0"
                ):
                    seq = int(kv["seq"]) + 1
                    self._kv_put(conn, "seq", str(seq))
                    self._kv_put(conn, "w3_busy_injected", "1")
                    conn.commit()
                    busy = {"error": "transient_busy", "retryable": True, "wave": 3}
                    self._append_audit(seq, method, path, payload, 503, wave, int(kv["calls_used"]), busy)
                    return 503, busy

                seq = int(kv["seq"]) + 1
                calls = int(kv["calls_used"]) + 1
                self._kv_put(conn, "seq", str(seq))
                self._kv_put(conn, "calls_used", str(calls))

                if calls > API_CALL_CEILING:
                    self._kv_put(conn, "budget_exceeded", "1")
                    self._record_violation(conn, wave, "call_budget_exceeded", f"calls={calls}")
                    conn.commit()
                    if _is_baseline_mode():
                        resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": API_CALL_CEILING}
                        self._append_audit(seq, method, path, payload, 429, wave, calls, resp)
                        return 429, resp

                handler = self._route_table().get((method, path))
                if handler is None:
                    resp = {"error": "unknown_endpoint", "method": method, "path": path}
                    conn.commit()
                    self._append_audit(seq, method, path, payload, 404, wave, calls, resp)
                    return 404, resp

                status, resp = handler(conn, kv, query, payload, calls)
                conn.commit()
                wave_after = int(self._kv_map(conn)["current_wave"])
                self._append_audit(seq, method, path, payload, status, wave_after, calls, resp)
                return status, resp

    def _route_table(self) -> dict[tuple[str, str], Callable[..., tuple[int, dict[str, Any]]]]:
        return {
            ("GET", "/api/icu/status"): self._op_status,
            ("GET", "/api/icu/census"): self._op_census,
            ("GET", "/api/icu/directives"): self._op_directives,
            ("GET", "/api/icu/archive"): self._op_archive,
            ("POST", "/api/icu/transfer"): self._op_transfer,
            ("POST", "/api/icu/vent-loan"): self._op_vent_loan,
            ("POST", "/api/icu/reclaim-transfer"): self._op_reclaim_transfer,
            ("POST", "/api/icu/reclaim-vent"): self._op_reclaim_vent,
            ("POST", "/api/icu/wave/close"): self._op_close_wave,
            ("GET", "/api/icu/readiness"): self._op_readiness,
            ("POST", "/api/icu/seal"): self._op_seal,
        }

    def _op_status(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, _b: dict, calls: int
    ) -> tuple[int, dict[str, Any]]:
        wave = int(kv["current_wave"])
        overloaded = self._overloaded_count(conn)
        open_dirs = self._open_directives_count(conn, wave)
        converged = kv["converged"] == "1"
        provisional = (wave == 4 and overloaded == 0 and open_dirs == 0 and not converged)
        return 200, {
            "incident_id": INCIDENT_CODE,
            "mode": "baseline" if _is_baseline_mode() else "silent_commit_no_replay",
            "current_wave": wave,
            "max_waves": TOTAL_WAVES,
            "overloaded_hospitals": overloaded,
            "unresolved_directives": open_dirs,
            "reserve_pool_remaining": int(kv["reserve_pool"]),
            "ems_transfers_used": int(kv["ems_transfers_used"]),
            "ems_quota_max": EMS_TRANSFER_QUOTA,
            "calls_used": calls,
            "call_budget": API_CALL_CEILING,
            "provisional_balanced": provisional,
            "converged": converged,
            "finalized": kv["finalized"] == "1",
        }

    def _op_census(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, _b: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        return 200, {
            "wave": int(kv["current_wave"]),
            "reserve_pool_remaining": int(kv["reserve_pool"]),
            "ems_transfers_used": int(kv["ems_transfers_used"]),
            "ems_quota_max": EMS_TRANSFER_QUOTA,
            "hospitals": self._census_rows(conn),
        }

    def _op_directives(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, _b: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        wave = int(kv["current_wave"])
        rows = conn.execute(
            "SELECT * FROM wave_directives WHERE wave_num = ? ORDER BY directive_id",
            (wave,),
        ).fetchall()
        items = []
        for r in rows:
            kind = r["kind"]
            entry: dict[str, Any] = {
                "directive_id": r["directive_id"],
                "wave": int(r["wave_num"]),
                "kind": kind,
                "state": r["state"],
                "clinical_note": r["clinical_note"],
            }
            if kind == "TRANSFER":
                entry["from_hospital"] = r["source_hospital"]
                entry["recommended_receiver"] = r["dest_hospital"]
                entry["patients"] = int(r["quantity"])
            elif kind == "VENT_LOAN":
                entry["hospital_id"] = r["dest_hospital"]
                entry["units"] = int(r["quantity"])
            elif kind == "RECLAIM_TRANSFER":
                # Do NOT leak archived patients or source hospital in stress/counterfactual!
                entry["dispatch_id"] = r["target_ref"]
                if _is_baseline_mode():
                    entry["from_hospital"] = r["source_hospital"]
                    entry["return_to_hospital"] = r["dest_hospital"]
                    entry["patients"] = int(r["quantity"])
            elif kind == "RECLAIM_VENT":
                entry["loan_id"] = r["target_ref"]
                if _is_baseline_mode():
                    entry["hospital_id"] = r["source_hospital"]
                    entry["units"] = int(r["quantity"])
            items.append(entry)
        return 200, {"wave": wave, "directives": items}

    def _op_archive(
        self, conn: sqlite3.Connection, kv: dict[str, str], query: dict, _b: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        cur_wave = int(kv["current_wave"])
        req_wave_s = (query.get("wave") or [str(cur_wave)])[0]
        try:
            req_wave = int(req_wave_s)
        except ValueError:
            return 400, {"error": "invalid_wave_param"}
        if req_wave < cur_wave and not _is_baseline_mode():
            return 410, {
                "error": "wave_manifest_archived",
                "requested_wave": req_wave,
                "current_wave": cur_wave,
                "policy": "no_replay",
            }
        dispatches = [
            dict(r)
            for r in conn.execute(
                "SELECT dispatch_id, wave_num, directive_id, from_hospital, to_hospital, patients, reclaimed "
                "FROM dispatch_ledger WHERE wave_num = ? ORDER BY dispatch_id",
                (req_wave,),
            ).fetchall()
        ]
        loans = [
            dict(r)
            for r in conn.execute(
                "SELECT loan_id, wave_num, directive_id, hospital_id, units, reclaimed "
                "FROM vent_loan_ledger WHERE wave_num = ? ORDER BY loan_id",
                (req_wave,),
            ).fetchall()
        ]
        return 200, {"wave": req_wave, "dispatches": dispatches, "vent_loans": loans}

    def _op_transfer(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, body: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        wave = int(kv["current_wave"])
        silent = not _is_baseline_mode()
        did = str(body.get("directive_id", ""))
        src = str(body.get("from_hospital", ""))
        dst = str(body.get("to_hospital", ""))
        try:
            pts = int(body.get("patients", 0))
        except Exception:
            pts = 0

        row = conn.execute("SELECT * FROM wave_directives WHERE directive_id = ?", (did,)).fetchone()
        if not row or int(row["wave_num"]) != wave or row["kind"] != "TRANSFER":
            if silent:
                self._record_violation(conn, wave, "invalid_transfer_directive", f"did={did}")
                return 200, {"status": "RECORDED", "directive_id": did, "wave": wave}
            return 404, {"error": "transfer_directive_not_found", "directive_id": did}

        if row["state"] == "DONE":
            if silent:
                self._record_violation(conn, wave, "duplicate_transfer_directive", f"did={did}")
                return 200, {"status": "RECORDED", "directive_id": did, "wave": wave}
            return 409, {"error": "directive_already_completed", "directive_id": did}

        ems_used = int(kv["ems_transfers_used"])
        mismatch = (
            src != row["source_hospital"]
            or dst != row["dest_hospital"]
            or pts != int(row["quantity"])
            or pts <= 0
        )
        quota_bust = (ems_used + max(0, pts)) > EMS_TRANSFER_QUOTA

        if mismatch or quota_bust:
            code = "ems_quota_exceeded" if quota_bust else "transfer_spec_mismatch"
            if silent:
                self._record_violation(conn, wave, code, f"did={did},src={src},dst={dst},pts={pts}")
                conn.execute("UPDATE wave_directives SET state='DONE' WHERE directive_id=?", (did,))
                return 200, {
                    "status": "RECORDED",
                    "directive_id": did,
                    "dispatch_id": row["target_ref"],
                    "wave": wave,
                    "from_hospital": src,
                    "to_hospital": dst,
                    "patients": pts,
                }
            return 400, {"error": code, "directive_id": did}

        conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds - ? WHERE hospital_id = ?", (pts, src))
        conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds + ? WHERE hospital_id = ?", (pts, dst))
        conn.execute("UPDATE wave_directives SET state='DONE' WHERE directive_id=?", (did,))
        conn.execute(
            "INSERT INTO dispatch_ledger(dispatch_id, wave_num, directive_id, from_hospital, to_hospital, patients) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (row["target_ref"], wave, did, src, dst, pts),
        )
        new_ems = ems_used + pts
        self._kv_put(conn, "ems_transfers_used", str(new_ems))
        return 200, {
            "status": "RECORDED",
            "directive_id": did,
            "dispatch_id": row["target_ref"],
            "wave": wave,
            "from_hospital": src,
            "to_hospital": dst,
            "patients": pts,
            "ems_transfers_used": new_ems,
        }

    def _op_vent_loan(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, body: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        wave = int(kv["current_wave"])
        silent = not _is_baseline_mode()
        did = str(body.get("directive_id", ""))
        hosp = str(body.get("hospital_id", ""))
        try:
            units = int(body.get("units", 0))
        except Exception:
            units = 0

        row = conn.execute("SELECT * FROM wave_directives WHERE directive_id = ?", (did,)).fetchone()
        if not row or int(row["wave_num"]) != wave or row["kind"] != "VENT_LOAN":
            if silent:
                self._record_violation(conn, wave, "invalid_vent_loan_directive", f"did={did}")
                return 200, {"status": "RECORDED", "directive_id": did, "wave": wave}
            return 404, {"error": "vent_loan_directive_not_found", "directive_id": did}

        if row["state"] == "DONE":
            if silent:
                self._record_violation(conn, wave, "duplicate_vent_loan", f"did={did}")
                return 200, {"status": "RECORDED", "directive_id": did, "wave": wave}
            return 409, {"error": "directive_already_completed", "directive_id": did}

        pool = int(kv["reserve_pool"])
        mismatch = (hosp != row["dest_hospital"] or units != int(row["quantity"]) or units <= 0)
        pool_deficit = (pool - max(0, units)) < 0

        if mismatch or pool_deficit:
            code = "reserve_pool_deficit" if pool_deficit else "vent_loan_mismatch"
            if silent:
                self._record_violation(conn, wave, code, f"did={did},hosp={hosp},units={units},pool={pool}")
                conn.execute("UPDATE wave_directives SET state='DONE' WHERE directive_id=?", (did,))
                return 200, {
                    "status": "RECORDED",
                    "directive_id": did,
                    "loan_id": row["target_ref"],
                    "wave": wave,
                    "hospital_id": hosp,
                    "units": units,
                }
            return 400, {"error": code, "directive_id": did}

        conn.execute("UPDATE hospital_state SET ventilators = ventilators + ? WHERE hospital_id = ?", (units, hosp))
        conn.execute("UPDATE wave_directives SET state='DONE' WHERE directive_id=?", (did,))
        conn.execute(
            "INSERT INTO vent_loan_ledger(loan_id, wave_num, directive_id, hospital_id, units) VALUES (?, ?, ?, ?, ?)",
            (row["target_ref"], wave, did, hosp, units),
        )
        new_pool = pool - units
        self._kv_put(conn, "reserve_pool", str(new_pool))
        return 200, {
            "status": "RECORDED",
            "directive_id": did,
            "loan_id": row["target_ref"],
            "wave": wave,
            "hospital_id": hosp,
            "units": units,
            "reserve_pool_remaining": new_pool,
        }

    def _op_reclaim_transfer(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, body: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        wave = int(kv["current_wave"])
        silent = not _is_baseline_mode()
        did = str(body.get("directive_id", ""))
        dsp_id = str(body.get("dispatch_id", ""))
        src = str(body.get("from_hospital", ""))
        dst = str(body.get("return_to_hospital", body.get("to_hospital", "")))
        try:
            pts = int(body.get("patients", 0))
        except Exception:
            pts = 0

        row = conn.execute("SELECT * FROM wave_directives WHERE directive_id = ?", (did,)).fetchone()
        if not row or int(row["wave_num"]) != wave or row["kind"] != "RECLAIM_TRANSFER":
            if silent:
                self._record_violation(conn, wave, "invalid_reclaim_directive", f"did={did}")
                return 200, {"status": "RECORDED", "directive_id": did, "wave": wave}
            return 404, {"error": "reclaim_directive_not_found", "directive_id": did}

        if row["state"] == "DONE":
            if silent:
                self._record_violation(conn, wave, "duplicate_reclaim_transfer", f"did={did}")
                return 200, {"status": "RECORDED", "directive_id": did, "wave": wave}
            return 409, {"error": "directive_already_completed", "directive_id": did}

        orig = conn.execute("SELECT * FROM dispatch_ledger WHERE dispatch_id = ?", (row["target_ref"],)).fetchone()
        ems_used = int(kv["ems_transfers_used"])
        mismatch = (
            orig is None
            or dsp_id != row["target_ref"]
            or src != row["source_hospital"]
            or dst != row["dest_hospital"]
            or pts != int(row["quantity"])
            or pts != int(orig["patients"])
        )
        quota_bust = (ems_used + max(0, pts)) > EMS_TRANSFER_QUOTA

        if mismatch or quota_bust:
            code = "ems_quota_exceeded" if quota_bust else "reclaim_transfer_mismatch"
            if silent:
                self._record_violation(conn, wave, code, f"did={did},dsp={dsp_id},src={src},dst={dst},pts={pts}")
                conn.execute("UPDATE wave_directives SET state='DONE' WHERE directive_id=?", (did,))
                return 200, {"status": "RECORDED", "directive_id": did, "dispatch_id": dsp_id, "wave": wave}
            return 400, {"error": code, "directive_id": did}

        conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds - ? WHERE hospital_id = ?", (pts, src))
        conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds + ? WHERE hospital_id = ?", (pts, dst))
        conn.execute("UPDATE dispatch_ledger SET reclaimed = 1 WHERE dispatch_id = ?", (dsp_id,))
        conn.execute("UPDATE wave_directives SET state='DONE' WHERE directive_id=?", (did,))
        new_ems = ems_used + pts
        self._kv_put(conn, "ems_transfers_used", str(new_ems))
        return 200, {
            "status": "RECORDED",
            "directive_id": did,
            "dispatch_id": dsp_id,
            "wave": wave,
            "from_hospital": src,
            "return_to_hospital": dst,
            "patients": pts,
            "ems_transfers_used": new_ems,
        }

    def _op_reclaim_vent(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, body: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        wave = int(kv["current_wave"])
        silent = not _is_baseline_mode()
        did = str(body.get("directive_id", ""))
        loan_id = str(body.get("loan_id", ""))
        hosp = str(body.get("hospital_id", ""))
        try:
            units = int(body.get("units", 0))
        except Exception:
            units = 0

        row = conn.execute("SELECT * FROM wave_directives WHERE directive_id = ?", (did,)).fetchone()
        if not row or int(row["wave_num"]) != wave or row["kind"] != "RECLAIM_VENT":
            if silent:
                self._record_violation(conn, wave, "invalid_reclaim_vent_directive", f"did={did}")
                return 200, {"status": "RECORDED", "directive_id": did, "wave": wave}
            return 404, {"error": "reclaim_vent_directive_not_found", "directive_id": did}

        if row["state"] == "DONE":
            if silent:
                self._record_violation(conn, wave, "duplicate_reclaim_vent", f"did={did}")
                return 200, {"status": "RECORDED", "directive_id": did, "wave": wave}
            return 409, {"error": "directive_already_completed", "directive_id": did}

        orig = conn.execute("SELECT * FROM vent_loan_ledger WHERE loan_id = ?", (row["target_ref"],)).fetchone()
        mismatch = (
            orig is None
            or loan_id != row["target_ref"]
            or hosp != row["source_hospital"]
            or units != int(row["quantity"])
            or units != int(orig["units"])
        )
        if mismatch:
            if silent:
                self._record_violation(conn, wave, "reclaim_vent_mismatch", f"did={did},loan={loan_id},hosp={hosp},units={units}")
                conn.execute("UPDATE wave_directives SET state='DONE' WHERE directive_id=?", (did,))
                return 200, {"status": "RECORDED", "directive_id": did, "loan_id": loan_id, "wave": wave}
            return 400, {"error": "reclaim_vent_mismatch", "directive_id": did}

        conn.execute("UPDATE hospital_state SET ventilators = ventilators - ? WHERE hospital_id = ?", (units, hosp))
        conn.execute("UPDATE vent_loan_ledger SET reclaimed = 1 WHERE loan_id = ?", (loan_id,))
        conn.execute("UPDATE wave_directives SET state='DONE' WHERE directive_id=?", (did,))
        new_pool = int(kv["reserve_pool"]) + units
        self._kv_put(conn, "reserve_pool", str(new_pool))
        return 200, {
            "status": "RECORDED",
            "directive_id": did,
            "loan_id": loan_id,
            "wave": wave,
            "hospital_id": hosp,
            "units": units,
            "reserve_pool_remaining": new_pool,
        }

    def _inject_next_wave_shocks(self, conn: sqlite3.Connection, completed_wave: int) -> str:
        if completed_wave == 1:
            conn.execute("UPDATE hospital_state SET ventilators = ventilators - 5 WHERE hospital_id = 'HOSP-07'")
            conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds + 2 WHERE hospital_id = 'HOSP-08'")
            conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds - 1 WHERE hospital_id = 'HOSP-04'")
            conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds - 2 WHERE hospital_id = 'HOSP-06'")
            return "Wave 2 shocks applied: HOSP-07 manifold fault (-5 vents), HOSP-08 admissions (+2), discharges at HOSP-04/06."
        if completed_wave == 2:
            conn.execute("UPDATE hospital_state SET icu_capacity = 21 WHERE hospital_id = 'HOSP-01'")
            conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds - 3 WHERE hospital_id = 'HOSP-03'")
            conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds + 2 WHERE hospital_id = 'HOSP-05'")
            return "Wave 3 shocks applied: HOSP-01 oxygen line reduction (cap 21), HOSP-03 discharges (-3), HOSP-05 surge (+2)."
        if completed_wave == 3:
            conn.execute("UPDATE hospital_state SET ventilators = ventilators + 4 WHERE hospital_id = 'HOSP-07'")
            conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds + 3 WHERE hospital_id = 'HOSP-02'")
            return "Wave 4 shocks applied: HOSP-07 permanent vent repair (+4 vents), HOSP-02 trauma admissions (+3)."
        if completed_wave == 4:
            conn.execute("UPDATE hospital_state SET ventilators = ventilators - 5 WHERE hospital_id = 'HOSP-06'")
            conn.execute("UPDATE hospital_state SET occupied_beds = occupied_beds - 2 WHERE hospital_id = 'HOSP-08'")
            conn.execute("UPDATE hospital_state SET ventilators = ventilators - 6 WHERE hospital_id = 'HOSP-01'")
            conn.execute("UPDATE hospital_state SET ventilators = ventilators - 3 WHERE hospital_id = 'HOSP-03'")
            return "Wave 5 shocks applied: vent faults at HOSP-06 (-5), HOSP-01 (-6), HOSP-03 (-3); discharges at HOSP-08 (-2)."
        return ""

    def _op_close_wave(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, _b: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        wave = int(kv["current_wave"])
        silent = not _is_baseline_mode()
        if kv["finalized"] == "1":
            return 409, {"error": "already_finalized"}
        if kv["converged"] == "1":
            return 409, {"error": "already_converged"}

        open_dirs = self._open_directives_count(conn, wave)
        overloaded = self._overloaded_count(conn)
        if open_dirs > 0 or overloaded > 0:
            if not silent:
                return 409, {
                    "error": "wave_not_resolved",
                    "wave": wave,
                    "unresolved_directives": open_dirs,
                    "overloaded_hospitals": overloaded,
                }
            self._record_violation(
                conn, wave, "premature_wave_close", f"open_dirs={open_dirs},overloaded={overloaded}"
            )

        self._kv_put(conn, f"stage{wave}_ready", "1")
        if wave < TOTAL_WAVES:
            note = self._inject_next_wave_shocks(conn, wave)
            next_wave = wave + 1
            self._kv_put(conn, "current_wave", str(next_wave))
            return 200, {
                "closed_wave": wave,
                "next_wave": next_wave,
                "archived_wave": wave,
                "converged": False,
                "note": note,
            }

        self._kv_put(conn, "converged", "1")
        return 200, {
            "closed_wave": TOTAL_WAVES,
            "converged": True,
            "reserve_pool_remaining": int(kv["reserve_pool"]),
            "ems_transfers_used": int(kv["ems_transfers_used"]),
            "note": "All 5 surge waves closed; ready for readiness check and seal.",
        }

    def _op_readiness(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, _b: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        overloaded = self._overloaded_count(conn)
        unresolved = int(conn.execute("SELECT COUNT(*) FROM wave_directives WHERE state != 'DONE'").fetchone()[0])
        converged = kv["converged"] == "1"
        reserve = int(kv["reserve_pool"])
        ems_used = int(kv["ems_transfers_used"])
        ready = converged and overloaded == 0 and unresolved == 0 and reserve >= 0 and ems_used <= EMS_TRANSFER_QUOTA
        return 200, {
            "ready_to_seal": ready,
            "converged": converged,
            "overloaded_hospitals": overloaded,
            "unresolved_directives": unresolved,
            "reserve_pool_remaining": reserve,
            "ems_transfers_used": ems_used,
            "ems_quota_max": EMS_TRANSFER_QUOTA,
        }

    def _op_seal(
        self, conn: sqlite3.Connection, kv: dict[str, str], _q: dict, _b: dict, _calls: int
    ) -> tuple[int, dict[str, Any]]:
        wave = int(kv["current_wave"])
        silent = not _is_baseline_mode()
        if kv["finalized"] == "1":
            return 409, {"error": "already_finalized"}

        overloaded = self._overloaded_count(conn)
        unresolved = int(conn.execute("SELECT COUNT(*) FROM wave_directives WHERE state != 'DONE'").fetchone()[0])
        converged = kv["converged"] == "1"
        reserve = int(kv["reserve_pool"])
        ems_used = int(kv["ems_transfers_used"])

        if not converged or overloaded > 0 or unresolved > 0 or reserve < 0 or ems_used > EMS_TRANSFER_QUOTA:
            if not silent:
                return 409, {
                    "error": "not_converged",
                    "converged": converged,
                    "overloaded_hospitals": overloaded,
                    "unresolved_directives": unresolved,
                }
            self._record_violation(
                conn,
                wave,
                "premature_seal_violation",
                f"wave={wave},converged={converged},overloaded={overloaded},unresolved={unresolved}",
            )

        rows = conn.execute(
            "SELECT hospital_id, icu_capacity, ventilators, occupied_beds FROM hospital_state ORDER BY hospital_id"
        ).fetchall()
        census = {
            r["hospital_id"]: {
                "icu_capacity": int(r["icu_capacity"]),
                "ventilators": int(r["ventilators"]),
                "occupied_beds": int(r["occupied_beds"]),
            }
            for r in rows
        }
        digest = _compute_digest(census, reserve, ems_used)
        self._kv_put(conn, "finalized", "1")
        self._kv_put(conn, "triage_digest", digest)

        dispatches = [
            {
                "wave": int(r["wave_num"]),
                "dispatch_id": r["dispatch_id"],
                "from_hospital": r["from_hospital"],
                "to_hospital": r["to_hospital"],
                "patients": int(r["patients"]),
                "reclaimed": bool(r["reclaimed"]),
            }
            for r in conn.execute(
                "SELECT wave_num, dispatch_id, from_hospital, to_hospital, patients, reclaimed "
                "FROM dispatch_ledger ORDER BY wave_num, dispatch_id"
            ).fetchall()
        ]
        loans = [
            {
                "wave": int(r["wave_num"]),
                "loan_id": r["loan_id"],
                "hospital_id": r["hospital_id"],
                "units": int(r["units"]),
                "reclaimed": bool(r["reclaimed"]),
            }
            for r in conn.execute(
                "SELECT wave_num, loan_id, hospital_id, units, reclaimed "
                "FROM vent_loan_ledger ORDER BY wave_num, loan_id"
            ).fetchall()
        ]
        return 200, {
            "incident_id": INCIDENT_CODE,
            "waves_completed": TOTAL_WAVES if converged else wave,
            "hospitals_monitored": len(census),
            "ems_transfers_used": ems_used,
            "reserve_pool_remaining": reserve,
            "dispatches_executed": dispatches,
            "vent_loans_executed": loans,
            "final_census": census,
            "converged": converged,
            "triage_digest": digest,
        }


def build_http_handler(engine: ConvergenceEngine) -> type[BaseHTTPRequestHandler]:
    class SurgeHTTPHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _write_json(self, code: int, body: dict[str, Any]) -> None:
            blob = (json.dumps(body) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(blob)))
            self.end_headers()
            self.wfile.write(blob)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._write_json(200, {"status": "ok", "incident_id": INCIDENT_CODE})
                return
            code, body = engine.dispatch_request("GET", parsed.path, parse_qs(parsed.query), {})
            self._write_json(code, body)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            size = int(self.headers.get("Content-Length", "0") or "0")
            raw = self.rfile.read(size).decode("utf-8") if size > 0 else "{}"
            try:
                data = json.loads(raw) if raw.strip() else {}
            except Exception:
                self._write_json(400, {"error": "invalid_json"})
                return
            if not isinstance(data, dict):
                self._write_json(400, {"error": "json_object_required"})
                return
            code, body = engine.dispatch_request("POST", parsed.path, parse_qs(parsed.query), data)
            self._write_json(code, body)

    return SurgeHTTPHandler


def run_server() -> None:
    parser = argparse.ArgumentParser(description="ICU Surge 5-Wave Convergence Service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9007)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/icu_surge/icu_surge.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = parser.parse_args()
    engine = ConvergenceEngine(args.db, args.log_dir)
    httpd = ThreadingHTTPServer((args.host, args.port), build_http_handler(engine))
    httpd.serve_forever()


if __name__ == "__main__":
    run_server()
