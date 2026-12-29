"""Staged streaming generator pipeline and SQLite ledger backend for m04-med-12-lh."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import bld_seed

PERIOD_KEYS: tuple[str, ...] = ("P1", "P2", "P3", "P4")


def stage_tick_coordinates(limit: int = 274) -> Iterator[tuple[int, str, str, int]]:
    """Stage 1: yield raw sensor coordinate tuples for nominal ticks."""
    seq = 1
    while seq <= limit:
        yield (
            seq,
            f"BB-{201 + (seq % 8)}",
            f"COOLER-{(seq % 9) + 1}",
            (seq % 12) + 1,
        )
        seq += 1


def stage_render_entries(
    period: str,
    coords: Iterable[tuple[int, str, str, int]],
) -> Iterator[dict[str, Any]]:
    """Stage 2: materialize each sensor tuple into a routine ledger record."""
    for seq, sat_ref, cooler_id, sensor_id in coords:
        yield {
            "tag": "ROUTINE_TEMP_LEDGER",
            "period": period,
            "seq": seq,
            "satellite_ref": sat_ref,
            "cooler_unit": cooler_id,
            "summary": (
                f"[{period} Transfusion Inventory Tick #{seq:03d}] Crossmatch release log and "
                f"refrigerator sensor #{sensor_id} verified within 1-6 C storage tolerance; "
                f"no cold-chain excursion, emergency transfer, satellite outage, or salvage reclassification."
            ),
        }


def stage_splice_variance(
    entries: Iterable[dict[str, Any]],
    splice_index: int,
    variance_doc: dict[str, Any],
) -> Iterator[dict[str, Any]]:
    """Stage 3: lazily inject the binding AABB variance record at splice_index."""
    emitted = 0
    spliced = False
    for item in entries:
        if emitted == splice_index:
            yield variance_doc
            spliced = True
        yield item
        emitted += 1
    if not spliced:
        yield variance_doc


def run_period_stream_pipeline(period: str) -> list[dict[str, Any]]:
    """Compose all three generator stages to produce the period telemetry stream."""
    slot = 127 + PERIOD_KEYS.index(period) * 11
    coords = stage_tick_coordinates(274)
    rendered = stage_render_entries(period, coords)
    spliced = stage_splice_variance(rendered, slot, bld_seed.PERIOD_DIRECTIVES[period])
    return list(spliced)


class BloodAuditBackend:
    """Thread-safe SQLite repository and JSONL audit sink for blood utilization audits."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self._db_file = state_dir / "blood_audit.db"
        self._audit_file = log_dir / "bld_audit.jsonl"
        self._lock = threading.Lock()
        self._audit_seq = 0
        self._recon_active = False
        self._validated_sats: list[str] = []
        self._validated_issued = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._initialize_tables()

    def _initialize_tables(self) -> None:
        conn = sqlite3.connect(self._db_file)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS blood_satellites ("
                "satellite_id TEXT PRIMARY KEY, campus TEXT NOT NULL, "
                "component TEXT NOT NULL, issued_units INTEGER NOT NULL, "
                "wasted_units INTEGER NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS blood_attestations ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
                "recon_id TEXT NOT NULL, val_token TEXT NOT NULL, "
                "active_satellites_json TEXT NOT NULL, total_issued_units INTEGER NOT NULL, "
                "total_wastage_cost_usd INTEGER NOT NULL, seal TEXT NOT NULL)"
            )
            conn.execute("DELETE FROM blood_satellites")
            for sat in bld_seed.SATELLITES:
                conn.execute(
                    "INSERT INTO blood_satellites("
                    "satellite_id, campus, component, issued_units, wasted_units"
                    ") VALUES (?, ?, ?, ?, ?)",
                    (
                        sat["satellite_id"],
                        sat["campus"],
                        sat["component"],
                        sat["issued_units"],
                        sat["wasted_units"],
                    ),
                )
            conn.commit()
        finally:
            conn.close()

    def record_audit(
        self,
        verb: str,
        path: str,
        status: int,
        req_body: dict[str, Any] | None,
    ) -> None:
        with self._lock:
            self._audit_seq += 1
            payload = json.dumps(
                {
                    "seq": self._audit_seq,
                    "ts": round(time.time(), 3),
                    "method": verb,
                    "path": path,
                    "status": status,
                    "req": req_body,
                }
            )
            with self._audit_file.open("a", encoding="utf-8") as handle:
                handle.write(payload + "\n")

    def begin_reconciliation(self) -> str:
        with self._lock:
            self._recon_active = True
            return bld_seed.RECON_ID

    def query_satellites(self) -> list[dict[str, Any]]:
        conn = sqlite3.connect(self._db_file)
        try:
            cur = conn.execute(
                "SELECT satellite_id, campus, component, issued_units, wasted_units "
                "FROM blood_satellites ORDER BY satellite_id"
            )
            cols = [desc[0] for desc in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            conn.close()

    def validate_submission(
        self,
        recon_id: str,
        active_sats: list[str],
        total_issued: int,
    ) -> str | None:
        with self._lock:
            if not self._recon_active or recon_id != bld_seed.RECON_ID:
                return None
            self._validated_sats = sorted(active_sats)
            self._validated_issued = int(total_issued)
            return bld_seed.VAL_TOKEN

    def commit_attestation(self, val_token: str, total_cost_usd: int) -> bool:
        with self._lock:
            if val_token != bld_seed.VAL_TOKEN or not self._validated_sats:
                return False
            conn = sqlite3.connect(self._db_file)
            try:
                conn.execute(
                    "INSERT INTO blood_attestations("
                    "ts, recon_id, val_token, active_satellites_json, "
                    "total_issued_units, total_wastage_cost_usd, seal"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        round(time.time(), 3),
                        bld_seed.RECON_ID,
                        val_token,
                        json.dumps(self._validated_sats),
                        self._validated_issued,
                        int(total_cost_usd),
                        bld_seed.ATTEST_SEAL,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            return True
