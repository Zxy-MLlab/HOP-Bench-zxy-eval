#!/usr/bin/env python3
"""NamedTuple records, @route decorator registry, and SQLite ledger engine for m08-med-18-realxuzijun."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable, NamedTuple

from bmt_cohort import GENESIS_DIGEST, OPENING_COHORT, WEEK_ORDER, WEEKLY_LABS


class PatientMetrics(NamedTuple):
    anc_cells_ul: int
    platelets_k_ul: int
    donor_chimerism_pct: float
    gvhd_grade: int
    consec_anc_ge_500: int
    engraftment_tier: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "anc_cells_ul": self.anc_cells_ul,
            "platelets_k_ul": self.platelets_k_ul,
            "donor_chimerism_pct": self.donor_chimerism_pct,
            "gvhd_grade": self.gvhd_grade,
            "consec_anc_ge_500": self.consec_anc_ge_500,
            "engraftment_tier": self.engraftment_tier,
        }


class WeeklySnapshot(NamedTuple):
    week: str
    parent_digest: str
    handoff_digest: str
    patients: dict[str, dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return {
            "week": self.week,
            "parent_digest": self.parent_digest,
            "handoff_digest": self.handoff_digest,
            "patients": self.patients,
        }


class RouteResponse(NamedTuple):
    status: int
    body: dict[str, Any]
    audit_detail: dict[str, Any] | None = None
    audit_log: bool = True


class RouteEntry(NamedTuple):
    method: str
    pattern: re.Pattern[str]
    handler_name: str


_ROUTE_TABLE: list[RouteEntry] = []


def route(method: str, regex_path: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    compiled = re.compile(f"^{regex_path}$")

    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        _ROUTE_TABLE.append(RouteEntry(method.upper(), compiled, fn.__name__))
        return fn

    return decorator


def digest_week_payload(week: str, parent_digest: str, patients: dict[str, dict[str, Any]]) -> str:
    blob = json.dumps(
        {"week": week, "parent_digest": parent_digest, "patients": patients},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()[:24]


def purge_workspace_scratch(workspace: Path) -> int:
    scratch = workspace / "work"
    scratch.mkdir(parents=True, exist_ok=True)
    count = 0
    for item in list(scratch.iterdir()):
        if item.is_dir() and not item.is_symlink():
            shutil.rmtree(item)
        else:
            item.unlink()
        count += 1
    return count


class BmtLedgerEngine:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path) -> None:
        self._db_path = db_path
        self._workspace = workspace
        self._audit_file = log_dir / "audit.jsonl"
        self._lock = threading.Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seq = self._count_existing_logs()

    def _init_schema(self) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ledger_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS weekly_snapshots (
                    week TEXT PRIMARY KEY,
                    parent_digest TEXT NOT NULL,
                    handoff_digest TEXT NOT NULL,
                    patients_json TEXT NOT NULL,
                    committed_at REAL NOT NULL
                );
                INSERT OR IGNORE INTO ledger_meta (k, v) VALUES ('opening_locked', '0');
                INSERT OR IGNORE INTO ledger_meta (k, v) VALUES ('sealed', '0');
                INSERT OR IGNORE INTO ledger_meta (k, v) VALUES ('wipe_count', '0');
                """
            )
            conn.commit()

    def _count_existing_logs(self) -> int:
        if not self._audit_file.exists():
            return 0
        return sum(1 for ln in self._audit_file.read_text(encoding="utf-8").splitlines() if ln.strip())

    def _append_audit(self, method: str, path: str, status: int, detail: dict[str, Any] | None) -> None:
        self._seq += 1
        rec = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "detail": detail or {},
        }
        with self._audit_file.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def _meta_get(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM ledger_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def _meta_put(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO ledger_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, value),
        )

    def _load_snapshots(self, conn: sqlite3.Connection) -> dict[str, WeeklySnapshot]:
        rows = conn.execute(
            "SELECT week, parent_digest, handoff_digest, patients_json FROM weekly_snapshots"
        ).fetchall()
        return {
            wk: WeeklySnapshot(wk, pd, hd, json.loads(pj))
            for wk, pd, hd, pj in rows
        }

    def dispatch(self, method: str, path: str, raw_body: bytes) -> RouteResponse:
        verb = method.upper()
        if verb == "GET" and path == "/health":
            return RouteResponse(200, {"status": "ok", "service": "bmt_ledger"}, audit_log=False)

        payload: dict[str, Any] = {}
        if verb == "POST":
            try:
                parsed = json.loads(raw_body.decode("utf-8")) if raw_body else None
            except Exception:
                parsed = None
            if not isinstance(parsed, dict):
                with self._lock:
                    self._append_audit(verb, path, 400, {})
                return RouteResponse(400, {"error": "invalid_json"})
            payload = parsed

        with self._lock, sqlite3.connect(self._db_path) as conn:
            matched: RouteResponse | None = None
            for spec in _ROUTE_TABLE:
                if spec.method != verb:
                    continue
                m = spec.pattern.match(path)
                if m is not None:
                    fn = getattr(self, spec.handler_name)
                    matched = fn(conn, payload, **m.groupdict())
                    break

            outcome = matched if matched is not None else RouteResponse(404, {"error": "not_found"})
            if outcome.audit_log:
                self._append_audit(verb, path, outcome.status, outcome.audit_detail)
            return outcome

    @route("GET", r"/api/bmt/status")
    def on_status(self, conn: sqlite3.Connection, body: dict[str, Any]) -> RouteResponse:
        snaps = self._load_snapshots(conn)
        return RouteResponse(
            200,
            {
                "opening_locked": self._meta_get(conn, "opening_locked") == "1",
                "sealed": self._meta_get(conn, "sealed") == "1",
                "wipe_count": int(self._meta_get(conn, "wipe_count") or "0"),
                "committed_weeks": [w for w in WEEK_ORDER if w in snaps],
            },
        )

    @route("GET", r"/api/bmt/opening")
    def on_opening(self, conn: sqlite3.Connection, body: dict[str, Any]) -> RouteResponse:
        if self._meta_get(conn, "opening_locked") == "1":
            return RouteResponse(410, {"error": "opening_locked_after_week1_handoff"})
        return RouteResponse(
            200,
            {
                "genesis_digest": GENESIS_DIGEST,
                "week_order": list(WEEK_ORDER),
                "patients": OPENING_COHORT,
            },
        )

    @route("GET", r"/api/bmt/labs/(?P<week>[^/]+)")
    def on_labs(self, conn: sqlite3.Connection, body: dict[str, Any], week: str) -> RouteResponse:
        if week not in WEEKLY_LABS:
            return RouteResponse(404, {"error": f"unknown_week:{week}"})
        return RouteResponse(200, {"week": week, "labs": WEEKLY_LABS[week]}, audit_detail={"week": week})

    @route("GET", r"/api/bmt/snapshot/(?P<week>[^/]+)")
    def on_snapshot(self, conn: sqlite3.Connection, body: dict[str, Any], week: str) -> RouteResponse:
        snaps = self._load_snapshots(conn)
        snap = snaps.get(week)
        if snap is None:
            return RouteResponse(404, {"error": f"snapshot_not_found:{week}"})
        return RouteResponse(200, snap.as_dict(), audit_detail={"week": week})

    @route("POST", r"/api/bmt/handoff")
    def on_handoff(self, conn: sqlite3.Connection, body: dict[str, Any]) -> RouteResponse:
        week = body.get("week")
        parent_digest = body.get("parent_digest")
        patients = body.get("patients")

        if week not in WEEK_ORDER:
            return RouteResponse(400, {"error": "invalid_week"}, audit_detail={"week": week})

        snaps = self._load_snapshots(conn)
        if week in snaps:
            return RouteResponse(409, {"error": f"week_already_committed:{week}"}, audit_detail={"week": week})

        idx = len(snaps)
        if WEEK_ORDER[idx] != week:
            exp = WEEK_ORDER[idx]
            return RouteResponse(
                409,
                {"error": "out_of_order_week", "expected_week": exp},
                audit_detail={"week": week, "expected_week": exp},
            )

        expected_parent = GENESIS_DIGEST if idx == 0 else snaps[WEEK_ORDER[idx - 1]].handoff_digest
        if parent_digest != expected_parent:
            return RouteResponse(
                409,
                {"error": "parent_digest_mismatch"},
                audit_detail={"week": week, "reason": "parent_digest_mismatch"},
            )

        expected_pids = set(OPENING_COHORT.keys())
        if not isinstance(patients, dict) or set(patients.keys()) != expected_pids:
            return RouteResponse(400, {"error": "patients_incomplete"}, audit_detail={"week": week})

        normalized: dict[str, dict[str, Any]] = {}
        for pid in sorted(expected_pids):
            raw_entry = patients[pid]
            if not isinstance(raw_entry, dict):
                return RouteResponse(400, {"error": f"invalid_entry:{pid}"}, audit_detail={"week": week})
            try:
                reading = PatientMetrics(
                    anc_cells_ul=int(raw_entry["anc_cells_ul"]),
                    platelets_k_ul=int(raw_entry["platelets_k_ul"]),
                    donor_chimerism_pct=round(float(raw_entry["donor_chimerism_pct"]), 1),
                    gvhd_grade=int(raw_entry["gvhd_grade"]),
                    consec_anc_ge_500=int(raw_entry["consec_anc_ge_500"]),
                    engraftment_tier=str(raw_entry["engraftment_tier"]),
                )
            except (KeyError, TypeError, ValueError):
                return RouteResponse(400, {"error": f"malformed_fields:{pid}"}, audit_detail={"week": week})
            normalized[pid] = reading.as_dict()

        digest = digest_week_payload(week, parent_digest, normalized)
        conn.execute(
            "INSERT INTO weekly_snapshots (week, parent_digest, handoff_digest, patients_json, committed_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (week, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
        )
        self._meta_put(conn, "opening_locked", "1")
        wipes = int(self._meta_get(conn, "wipe_count") or "0") + 1
        self._meta_put(conn, "wipe_count", str(wipes))
        conn.commit()

        removed = purge_workspace_scratch(self._workspace)
        return RouteResponse(
            200,
            {
                "week": week,
                "parent_digest": parent_digest,
                "handoff_digest": digest,
                "opening_locked": True,
                "workspace_work_wiped": True,
                "wiped_entries": removed,
            },
            audit_detail={"week": week, "handoff_digest": digest, "wiped_entries": removed},
        )

    @route("POST", r"/api/bmt/seal")
    def on_seal(self, conn: sqlite3.Connection, body: dict[str, Any]) -> RouteResponse:
        snaps = self._load_snapshots(conn)
        if "WEEK_3" not in snaps:
            return RouteResponse(409, {"error": "week3_handoff_required"})
        if self._meta_get(conn, "sealed") == "1":
            return RouteResponse(409, {"error": "already_sealed"})
        final_digest = body.get("final_digest")
        if final_digest != snaps["WEEK_3"].handoff_digest:
            return RouteResponse(409, {"error": "final_digest_mismatch"})
        self._meta_put(conn, "sealed", "1")
        conn.commit()
        chain = {w: snaps[w].handoff_digest for w in WEEK_ORDER}
        return RouteResponse(
            200,
            {"sealed": True, "chain_digests": chain},
            audit_detail={"final_digest": final_digest},
        )
