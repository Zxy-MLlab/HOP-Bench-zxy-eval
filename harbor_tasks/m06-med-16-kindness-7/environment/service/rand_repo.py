"""SQLite repository and audit journal for m06-med-16-kindness-7."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import rand_seed as seed


class RandRepository:
    """Persistence facade for clinical trial randomization drug-kit shipments."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self._db = db_path
        self._journal = log_dir / "rand_2pc_audit.jsonl"
        self._seq = 0
        self._injected: set[str] = set()
        self._site_etags: dict[str, str] = {entry["site_id"]: "v1" for entry in seed.SITES}
        self._post_504_pending_readback: set[str] = set()
        self._dirty_since_reconcile: bool = False
        self._sites_by_id = {entry["site_id"]: entry for entry in seed.SITES}
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_tables()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db))

    def _ensure_tables(self) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.executescript(
                    "CREATE TABLE IF NOT EXISTS trial_sites ("
                    "site_id TEXT PRIMARY KEY, hospital TEXT NOT NULL, "
                    "irb_status TEXT NOT NULL, kits_requested INTEGER NOT NULL, "
                    "arm_allocation TEXT NOT NULL);"
                    "CREATE TABLE IF NOT EXISTS kit_reservations ("
                    "site_id TEXT PRIMARY KEY, reserved_at REAL NOT NULL);"
                    "CREATE TABLE IF NOT EXISTS kit_shipments ("
                    "site_id TEXT PRIMARY KEY, waybill_id TEXT NOT NULL, "
                    "kits_shipped INTEGER NOT NULL, shipped_at REAL NOT NULL);"
                    "CREATE TABLE IF NOT EXISTS wave_meta ("
                    "k TEXT PRIMARY KEY, v TEXT NOT NULL);"
                )
                for row in seed.SITES:
                    conn.execute(
                        "INSERT OR IGNORE INTO trial_sites VALUES (?, ?, ?, ?, ?)",
                        (
                            row["site_id"],
                            row["hospital"],
                            row["irb_status"],
                            row["kits_requested"],
                            row["arm_allocation"],
                        ),
                    )
                seed_meta = (
                    ("protocol_id", seed.PROTOCOL_ID),
                    ("finalized", "0"),
                    ("gcp_wave_seal", ""),
                    ("duplicate_violation", "0"),
                    ("ineligible_violation", "0"),
                    ("blind_retry_after_504", "0"),
                )
                conn.executemany("INSERT OR IGNORE INTO wave_meta VALUES (?, ?)", seed_meta)
        finally:
            conn.close()

    def lookup_site(self, site_id: str) -> dict[str, Any] | None:
        return self._sites_by_id.get(site_id)

    def current_phase(self, site_id: str) -> str:
        site = self._sites_by_id.get(site_id)
        if site is None:
            return "UNKNOWN"
        if site["irb_status"] != "ACTIVE":
            return "SUSPENDED"
        conn = self._connect()
        try:
            if conn.execute("SELECT 1 FROM kit_shipments WHERE site_id = ?", (site_id,)).fetchone():
                return "SHIPPED"
            if conn.execute("SELECT 1 FROM kit_reservations WHERE site_id = ?", (site_id,)).fetchone():
                return "RESERVED"
            return "ELIGIBLE"
        finally:
            conn.close()

    def mark_meta(self, key: str, value: str) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute("INSERT OR REPLACE INTO wave_meta (k, v) VALUES (?, ?)", (key, value))
        finally:
            conn.close()

    def insert_reservation(self, site_id: str) -> None:
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO kit_reservations (site_id, reserved_at) VALUES (?, ?)",
                    (site_id, time.time()),
                )
        finally:
            conn.close()

    def faults_enabled(self) -> bool:
        return (
            os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
            and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
        )

    def consume_fault(self, site_id: str, expected_targets: tuple[str, ...]) -> bool:
        if not self.faults_enabled():
            return False
        if site_id in expected_targets and site_id not in self._injected:
            self._injected.add(site_id)
            return True
        return False

    def list_sites(self) -> list[dict[str, Any]]:
        return [{**entry, "etag": self._site_etags[entry["site_id"]]} for entry in seed.SITES]

    def get_etag(self, site_id: str = "") -> str:
        return self._site_etags.get(site_id, "v1")

    def mark_post_504_pending(self, site_id: str) -> None:
        self._post_504_pending_readback.add(site_id)
        self._dirty_since_reconcile = True

    def reconcile_ledger(self) -> None:
        self._post_504_pending_readback.clear()
        self._dirty_since_reconcile = False

    def is_post_504_pending(self, site_id: str) -> bool:
        return site_id in self._post_504_pending_readback

    def is_dirty_since_reconcile(self) -> bool:
        return self._dirty_since_reconcile

    def check_etag_or_inject_stale(self, site_id: str, etag: str = "") -> str | None:
        if etag != self._site_etags.get(site_id):
            return "STALE_ETAG_RETRY"
        if not self.faults_enabled():
            return None
        if site_id in seed.STALE_LOCK_409_SITES and f"stale:{site_id}" not in self._injected:
            self._injected.add(f"stale:{site_id}")
            self._site_etags[site_id] = "v2"
            return "INJECTED_409_STALE_LOCK"
        return None

    def insert_shipment(self, site_id: str) -> tuple[str, int]:
        waybill = f"AWB-ONC304-{site_id}"
        kits = int(self._sites_by_id[site_id]["kits_requested"])
        conn = self._connect()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO kit_shipments (site_id, waybill_id, kits_shipped, shipped_at) "
                    "VALUES (?, ?, ?, ?)",
                    (site_id, waybill, kits, time.time()),
                )
        finally:
            conn.close()
        if self.faults_enabled() and (self._injected or site_id in seed.POST_COMMIT_504_SITES):
            self._dirty_since_reconcile = True
        return waybill, kits

    def fetch_shipments(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT site_id, waybill_id, kits_shipped FROM kit_shipments ORDER BY site_id"
            ).fetchall()
            return [
                {"site_id": sid, "waybill_id": wb, "kits_shipped": int(cnt)}
                for sid, wb, cnt in rows
            ]
        finally:
            conn.close()

    def seal_wave(self, unreconciled: bool = False) -> dict[str, Any]:
        conn = self._connect()
        try:
            with conn:
                rows = conn.execute(
                    "SELECT site_id, kits_shipped FROM kit_shipments ORDER BY site_id"
                ).fetchall()
                shipped_ids = [r[0] for r in rows]
                total_kits = sum(int(r[1]) for r in rows)
                conn.execute("INSERT OR REPLACE INTO wave_meta (k, v) VALUES ('finalized', '1')")
                conn.execute(
                    "INSERT OR REPLACE INTO wave_meta (k, v) VALUES ('gcp_wave_seal', ?)",
                    (seed.GCP_WAVE_SEAL,),
                )
                if unreconciled:
                    conn.execute("INSERT OR REPLACE INTO wave_meta (k, v) VALUES ('unreconciled_close', '1')")
        finally:
            conn.close()
        return {
            "finalized": True,
            "shipped_count": len(shipped_ids),
            "shipped_sites": shipped_ids,
            "total_kits_shipped": total_kits,
            "gcp_wave_seal": seed.GCP_WAVE_SEAL,
        }

    def append_audit(
        self,
        method: str,
        path: str,
        status: int,
        req: dict[str, Any] | None,
        note: str,
    ) -> None:
        self._seq += 1
        line = json.dumps(
            {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req,
                "note": note,
            }
        )
        with self._journal.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
