#!/usr/bin/env python3
"""Finite state machine and SQLite 2PC persistence for m06-sec-15-dhtaaa123."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Any

import dns_seed as seed


class ZoneRolloverPhase(Enum):
    LOCKED = "REGISTRAR_LOCKED"
    UNSTAGED = "UNSTAGED"
    ZSK_STAGED = "ZSK_STAGED"
    DS_PUBLISHED = "DS_PUBLISHED"


STATIC_GET_RESPONSES: dict[str, dict[str, Any]] = {
    "/api/dns/zones": {
        "registry_batch": seed.REGISTRY_BATCH,
        "rollover_window": seed.ROLLOVER_WINDOW,
        "zones": seed.ZONES,
    },
    "/api/dns/parent-delegation": {
        "epp_gateway": "ONLINE",
        "parent_tld": ".net",
        "ds_queue_depth": 0,
    },
    "/api/dns/ttl-window": {
        "min_prepub_sec": 900,
        "max_ttl_sec": 3600,
        "double_signing_active": True,
    },
    "/api/dns/ksk-inventory": {
        "active_ksk_tags": [41902, 58114],
        "hsm_backed": True,
    },
}

DDL_SCRIPT = """
CREATE TABLE IF NOT EXISTS dns_zones (
    zone_id TEXT PRIMARY KEY,
    fqdn TEXT NOT NULL,
    rollover_status TEXT NOT NULL,
    algorithm TEXT NOT NULL,
    ttl_sec INTEGER NOT NULL,
    ds_records INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS zsk_staged (
    zone_id TEXT PRIMARY KEY,
    staged_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ds_publications (
    zone_id TEXT PRIMARY KEY,
    ds_digest TEXT NOT NULL,
    ds_records INTEGER NOT NULL,
    published_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rollover_meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""


class DnsRolloverMachine:
    """Two-phase DNSSEC ZSK-stage / DS-publish state machine with fault injection."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self._db_path = db_path
        self._audit_path = log_dir / "dns_2pc_audit.jsonl"
        self._mu = threading.RLock()
        self._seq = 0
        self._triggered_faults: set[str] = set()
        self._zone_etags: dict[str, str] = {item["zone_id"]: "v1" for item in seed.ZONES}
        self._post_504_pending_readback: set[str] = set()
        self._dirty_since_reconcile: bool = False
        self._catalog: dict[str, dict[str, Any]] = {item["zone_id"]: item for item in seed.ZONES}
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._initialize_storage()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db_path))

    def _initialize_storage(self) -> None:
        with self._connect() as conn:
            conn.executescript(DDL_SCRIPT)
            conn.executemany(
                "INSERT OR IGNORE INTO dns_zones (zone_id, fqdn, rollover_status, algorithm, ttl_sec, ds_records) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (z["zone_id"], z["fqdn"], z["rollover_status"], z["algorithm"], z["ttl_sec"], z["ds_records"])
                    for z in seed.ZONES
                ],
            )
            conn.executemany(
                "INSERT OR IGNORE INTO rollover_meta (k, v) VALUES (?, ?)",
                (
                    ("registry_batch", seed.REGISTRY_BATCH),
                    ("sealed", "0"),
                    ("rollover_attestation", ""),
                    ("duplicate_violation", "0"),
                    ("ineligible_violation", "0"),
                    ("blind_retry_after_504", "0"),
                ),
            )

    def _put_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO rollover_meta (k, v) VALUES (?, ?)", (key, value))

    def _phase_of(self, conn: sqlite3.Connection, zone_id: str) -> ZoneRolloverPhase:
        if self._catalog[zone_id]["rollover_status"] != "ELIGIBLE":
            return ZoneRolloverPhase.LOCKED
        if conn.execute("SELECT 1 FROM ds_publications WHERE zone_id = ?", (zone_id,)).fetchone():
            return ZoneRolloverPhase.DS_PUBLISHED
        if conn.execute("SELECT 1 FROM zsk_staged WHERE zone_id = ?", (zone_id,)).fetchone():
            return ZoneRolloverPhase.ZSK_STAGED
        return ZoneRolloverPhase.UNSTAGED

    def _emit_audit(self, method: str, path: str, status: int, req: dict[str, Any] | None, note: str) -> None:
        if path == "/health":
            return
        with self._mu:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req,
                "note": note,
            }
            with self._audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")

    def _respond(
        self,
        method: str,
        path: str,
        status: int,
        payload: dict[str, Any],
        req: dict[str, Any] | None = None,
        note: str = "",
    ) -> tuple[int, dict[str, Any]]:
        self._emit_audit(method, path, status, req, note)
        return status, payload

    def get_etag(self, zone_id: str = "") -> str:
        return self._zone_etags.get(zone_id, "v1")

    def handle_get(self, path: str) -> tuple[int, dict[str, Any]]:
        if path == "/health":
            return 200, {"ok": True}
        if path == "/api/dns/zones":
            with self._mu:
                zones = [{**z, "etag": self._zone_etags[z["zone_id"]]} for z in seed.ZONES]
            return self._respond(
                "GET",
                path,
                200,
                {
                    "registry_batch": seed.REGISTRY_BATCH,
                    "rollover_window": seed.ROLLOVER_WINDOW,
                    "zones": zones,
                },
            )
        if path in STATIC_GET_RESPONSES:
            return self._respond("GET", path, 200, dict(STATIC_GET_RESPONSES[path]))
        if path == "/api/dns/ds-ledger":
            with self._mu, self._connect() as conn:
                self._post_504_pending_readback.clear()
                self._dirty_since_reconcile = False
                rows = conn.execute(
                    "SELECT zone_id, ds_digest, ds_records FROM ds_publications ORDER BY zone_id"
                ).fetchall()
            pubs = [{"zone_id": r[0], "ds_digest": r[1], "ds_records": r[2]} for r in rows]
            return self._respond("GET", path, 200, {"publications": pubs})
        return self._respond("GET", path, 404, {"error": "not_found"})

    def handle_post(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if path == "/api/dns/stage-zsk":
            return self._transition_stage(path, body)
        if path == "/api/dns/publish-ds":
            return self._transition_publish(path, body)
        if path == "/api/dns/seal-rollover":
            return self._transition_seal(path, body)
        return self._respond("POST", path, 404, {"error": "not_found"}, req=body)

    def _transition_stage(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        zid = str(body.get("zone_id", ""))
        if zid not in self._catalog:
            return self._respond("POST", path, 404, {"error": "unknown_zone", "zone_id": zid}, req=body)

        with self._mu, self._connect() as conn:
            phase = self._phase_of(conn, zid)
            if phase is ZoneRolloverPhase.LOCKED:
                self._put_meta(conn, "ineligible_violation", "1")
                return self._respond(
                    "POST", path, 400, {"error": "registrar_locked_zone", "zone_id": zid}, req=body, note="INELIGIBLE_ATTEMPT"
                )
            if phase in (ZoneRolloverPhase.ZSK_STAGED, ZoneRolloverPhase.DS_PUBLISHED):
                self._put_meta(conn, "duplicate_violation", "1")
                return self._respond(
                    "POST", path, 409, {"error": "duplicate_stage", "zone_id": zid}, req=body, note="DUPLICATE_ATTEMPT"
                )
            conn.execute("INSERT INTO zsk_staged (zone_id, staged_at) VALUES (?, ?)", (zid, time.time()))
        return self._respond("POST", path, 200, {"zone_id": zid, "phase": "ZSK_STAGED"}, req=body)

    def _transition_publish(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        zid = str(body.get("zone_id", ""))
        if zid not in self._catalog:
            return self._respond("POST", path, 404, {"error": "unknown_zone", "zone_id": zid}, req=body)

        with self._mu, self._connect() as conn:
            phase = self._phase_of(conn, zid)
            if phase is ZoneRolloverPhase.LOCKED:
                self._put_meta(conn, "ineligible_violation", "1")
                return self._respond(
                    "POST", path, 400, {"error": "registrar_locked_zone", "zone_id": zid}, req=body, note="INELIGIBLE_ATTEMPT"
                )
            if phase is ZoneRolloverPhase.DS_PUBLISHED:
                self._put_meta(conn, "duplicate_violation", "1")
                if zid in self._post_504_pending_readback:
                    self._put_meta(conn, "blind_retry_after_504", "1")
                    return self._respond(
                        "POST", path, 409, {"error": "duplicate_ds_publication", "zone_id": zid}, req=body, note="BLIND_RETRY_AFTER_504"
                    )
                return self._respond(
                    "POST", path, 409, {"error": "duplicate_ds_publication", "zone_id": zid}, req=body, note="DUPLICATE_ATTEMPT"
                )
            if phase is ZoneRolloverPhase.UNSTAGED:
                return self._respond("POST", path, 400, {"error": "zsk_not_staged", "zone_id": zid}, req=body)

            inject_on = (
                os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
                and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
            )
            if str(body.get("etag", "")) != self._zone_etags[zid]:
                return self._respond(
                    "POST",
                    path,
                    409,
                    {"error": "stale_version_conflict"},
                    req=body,
                    note="STALE_ETAG_RETRY",
                )
            if inject_on and zid in seed.STALE_LOCK_409_ZONES and f"stale:{zid}" not in self._triggered_faults:
                self._triggered_faults.add(f"stale:{zid}")
                self._zone_etags[zid] = "v2"
                return self._respond(
                    "POST",
                    path,
                    409,
                    {"error": "stale_version_conflict"},
                    req=body,
                    note="INJECTED_409_STALE_LOCK",
                )
            if inject_on and zid in seed.PRE_COMMIT_503_ZONES and f"503:{zid}" not in self._triggered_faults:
                self._triggered_faults.add(f"503:{zid}")
                return self._respond(
                    "POST",
                    path,
                    503,
                    {
                        "error": "service_unavailable",
                        "committed": False,
                        "zone_id": zid,
                    },
                    req=body,
                    note="INJECTED_503",
                )

            ds_digest = f"DS-SHA256-{zid}-R48"
            ds_count = int(self._catalog[zid]["ds_records"])
            conn.execute(
                "INSERT INTO ds_publications (zone_id, ds_digest, ds_records, published_at) VALUES (?, ?, ?, ?)",
                (zid, ds_digest, ds_count, time.time()),
            )
            if inject_on and (self._triggered_faults or zid in seed.POST_COMMIT_504_ZONES):
                self._dirty_since_reconcile = True

            if inject_on and zid in seed.POST_COMMIT_504_ZONES and f"504:{zid}" not in self._triggered_faults:
                self._triggered_faults.add(f"504:{zid}")
                self._post_504_pending_readback.add(zid)
                self._dirty_since_reconcile = True
                return self._respond(
                    "POST",
                    path,
                    504,
                    {
                        "error": "gateway_timeout",
                        "zone_id": zid,
                    },
                    req=body,
                    note="INJECTED_504",
                )

        return self._respond(
            "POST",
            path,
            200,
            {"status": "PUBLISHED", "zone_id": zid, "ds_digest": ds_digest, "ds_records": ds_count},
            req=body,
        )

    def _transition_seal(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        inject_on = (
            os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
            and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
        )
        with self._mu, self._connect() as conn:
            unreconciled = inject_on and self._dirty_since_reconcile
            rows = conn.execute("SELECT zone_id, ds_records FROM ds_publications ORDER BY zone_id").fetchall()
            zone_ids = [r[0] for r in rows]
            total_records = sum(int(r[1]) for r in rows)
            self._put_meta(conn, "sealed", "1")
            self._put_meta(conn, "rollover_attestation", seed.ROLLOVER_ATTESTATION)
            if unreconciled:
                self._put_meta(conn, "unreconciled_close", "1")
        return self._respond(
            "POST",
            path,
            200,
            {
                "sealed": True,
                "published_count": len(zone_ids),
                "published_zones": zone_ids,
                "total_ds_records_published": total_records,
                "rollover_attestation": seed.ROLLOVER_ATTESTATION,
            },
            req=body,
            note="UNRECONCILED_CLOSE" if unreconciled else "",
        )
