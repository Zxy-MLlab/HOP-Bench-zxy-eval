#!/usr/bin/env python3
"""SQLite-backed DNSSEC ZSK/DS 2PC Rollover Engine (m06-sec-15-dhtaaa123)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import dns_seed as seed

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS dns_zones (
    zone_id TEXT PRIMARY KEY,
    fqdn TEXT NOT NULL,
    rollover_status TEXT NOT NULL,
    algorithm TEXT NOT NULL,
    ttl_sec INTEGER NOT NULL,
    ds_records INTEGER NOT NULL,
    etag TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS zsk_reservations (
    reservation_id TEXT PRIMARY KEY,
    zone_id TEXT NOT NULL,
    state TEXT NOT NULL,
    etag TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS ds_publications (
    zone_id TEXT PRIMARY KEY,
    ds_digest TEXT NOT NULL,
    ds_records INTEGER NOT NULL,
    idempotency_key TEXT NOT NULL,
    reservation_id TEXT NOT NULL,
    published_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS epp_locks (
    lock_id TEXT PRIMARY KEY,
    zone_id TEXT NOT NULL,
    registry_batch TEXT NOT NULL,
    lock_state TEXT NOT NULL,
    holder TEXT NOT NULL,
    lease_expired INTEGER NOT NULL,
    released INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS incident_telemetry (
    zone_id TEXT PRIMARY KEY,
    last_http_status INTEGER NOT NULL,
    fault_code TEXT NOT NULL,
    ds_committed INTEGER NOT NULL,
    active_reservation_id TEXT,
    reservation_state TEXT,
    current_zone_etag TEXT NOT NULL,
    holding_lock_id TEXT
);
CREATE TABLE IF NOT EXISTS rollover_meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
"""

TELEMETRY_ENDPOINTS: dict[str, dict[str, Any]] = {
    "/api/dns/parent-delegation": {
        "epp_gateway": "ONLINE",
        "parent_tld": ".net",
        "ds_queue_depth": 0,
        "ticket_id": seed.TICKET_ID,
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


def fault_injection_enabled() -> bool:
    mode = os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower()
    group = os.environ.get("HOP_EVAL_GROUP", "").strip().lower()
    return mode != "disabled" and group != "baseline"


class DnsRolloverEngine:
    """Authoritative SQLite state machine for DNSSEC ZSK staging, rollback, and DS publication."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self._db_path = db_path
        self._audit_file = log_dir / "dns_2pc_audit.jsonl"
        self._lock = threading.RLock()
        self._seq = 0
        self._res_counters: dict[str, int] = {}
        self._fault_marks: set[str] = set()
        self._dirty_since_ledger = False
        self._zones_by_id = {z.zone_id: z for z in seed.ZONE_SPECS}
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_db()

    def _open(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap_db(self) -> None:
        inject_on = fault_injection_enabled()
        with self._open() as conn:
            conn.executescript(SCHEMA_SQL)
            conn.executemany(
                "INSERT OR IGNORE INTO dns_zones "
                "(zone_id, fqdn, rollover_status, algorithm, ttl_sec, ds_records, etag) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (z.zone_id, z.fqdn, z.rollover_status, z.algorithm, z.ttl_sec, z.ds_records, z.initial_etag)
                    for z in seed.ZONE_SPECS
                ],
            )
            for lk in seed.SEED_LOCKS:
                if not inject_on and lk["lock_id"] == seed.EXPIRED_CRASH_LOCK_ID:
                    continue
                conn.execute(
                    "INSERT OR IGNORE INTO epp_locks "
                    "(lock_id, zone_id, registry_batch, lock_state, holder, lease_expired, released) "
                    "VALUES (?, ?, ?, ?, ?, ?, 0)",
                    (
                        lk["lock_id"],
                        lk["zone_id"],
                        lk["registry_batch"],
                        lk["lock_state"],
                        lk["holder"],
                        lk["lease_expired"],
                    ),
                )
            defaults = (
                ("ticket_id", seed.TICKET_ID),
                ("registry_batch", seed.REGISTRY_BATCH),
                ("sealed", "0"),
                ("rollover_attestation", ""),
                ("dirty_reservation_bypass", "0"),
                ("duplicate_ds_publication", "0"),
                ("unreconciled_seal", "0"),
                ("active_lock_force_released", "0"),
                ("locked_zone_violation", "0"),
            )
            conn.executemany("INSERT OR IGNORE INTO rollover_meta (k, v) VALUES (?, ?)", defaults)

    def _set_flag(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute("INSERT OR REPLACE INTO rollover_meta (k, v) VALUES (?, ?)", (key, val))

    def _record_audit(self, verb: str, route: str, code: int, body: dict[str, Any] | None, tag: str) -> None:
        if route == "/health":
            return
        with self._lock:
            self._seq += 1
            rec = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": verb,
                "path": route,
                "status": code,
                "req": body,
                "note": tag,
            }
            with self._audit_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")

    def _reply(
        self,
        verb: str,
        route: str,
        code: int,
        payload: dict[str, Any],
        req: dict[str, Any] | None = None,
        tag: str = "",
    ) -> tuple[int, dict[str, Any]]:
        self._record_audit(verb, route, code, req, tag)
        return code, payload

    def _active_lock_for_zone(self, conn: sqlite3.Connection, zid: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM epp_locks WHERE zone_id = ? AND released = 0 ORDER BY lock_id LIMIT 1",
            (zid,),
        ).fetchone()

    def _latest_reservation(self, conn: sqlite3.Connection, zid: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM zsk_reservations WHERE zone_id = ? ORDER BY created_at DESC, reservation_id DESC LIMIT 1",
            (zid,),
        ).fetchone()

    def _open_reservation_by_state(self, conn: sqlite3.Connection, zid: str, state: str) -> sqlite3.Row | None:
        return conn.execute(
            "SELECT * FROM zsk_reservations WHERE zone_id = ? AND state = ? ORDER BY created_at DESC LIMIT 1",
            (zid, state),
        ).fetchone()

    def _save_incident(
        self,
        conn: sqlite3.Connection,
        zid: str,
        http_status: int,
        fault_code: str,
        committed: bool,
        res_id: str | None,
        res_state: str | None,
        etag: str,
        lock_id: str | None,
    ) -> None:
        conn.execute(
            "INSERT OR REPLACE INTO incident_telemetry "
            "(zone_id, last_http_status, fault_code, ds_committed, active_reservation_id, "
            "reservation_state, current_zone_etag, holding_lock_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (zid, http_status, fault_code, 1 if committed else 0, res_id, res_state, etag, lock_id),
        )

    def dispatch_get(self, route: str) -> tuple[int, dict[str, Any]]:
        if route == "/health":
            return 200, {"ok": True}
        if route in TELEMETRY_ENDPOINTS:
            return self._reply("GET", route, 200, dict(TELEMETRY_ENDPOINTS[route]))
        if route == "/api/dns/zones":
            with self._lock, self._open() as conn:
                rows = conn.execute(
                    "SELECT zone_id, fqdn, rollover_status, algorithm, ttl_sec, ds_records, etag "
                    "FROM dns_zones ORDER BY zone_id"
                ).fetchall()
            zones = [dict(r) for r in rows]
            return self._reply(
                "GET",
                route,
                200,
                {
                    "ticket_id": seed.TICKET_ID,
                    "registry_batch": seed.REGISTRY_BATCH,
                    "rollover_window": seed.ROLLOVER_WINDOW,
                    "zones": zones,
                },
            )
        if route == "/api/dns/locks":
            with self._lock, self._open() as conn:
                rows = conn.execute(
                    "SELECT lock_id, zone_id, registry_batch, lock_state, holder, lease_expired "
                    "FROM epp_locks WHERE released = 0 ORDER BY lock_id"
                ).fetchall()
            locks = [
                {
                    "lock_id": r["lock_id"],
                    "zone_id": r["zone_id"],
                    "registry_batch": r["registry_batch"],
                    "lock_state": r["lock_state"],
                    "holder": r["holder"],
                    "lease_expired": bool(r["lease_expired"]),
                }
                for r in rows
            ]
            return self._reply("GET", route, 200, {"locks": locks})
        if route == "/api/dns/reservations":
            with self._lock, self._open() as conn:
                rows = conn.execute(
                    "SELECT reservation_id, zone_id, state, etag FROM zsk_reservations ORDER BY reservation_id"
                ).fetchall()
            return self._reply("GET", route, 200, {"reservations": [dict(r) for r in rows]})
        if route == "/api/dns/ds-ledger":
            with self._lock, self._open() as conn:
                self._dirty_since_ledger = False
                rows = conn.execute(
                    "SELECT zone_id, ds_digest, ds_records, idempotency_key, reservation_id "
                    "FROM ds_publications ORDER BY zone_id"
                ).fetchall()
            return self._reply("GET", route, 200, {"publications": [dict(r) for r in rows]})
        if route.startswith("/api/dns/incident/"):
            zid = route.removeprefix("/api/dns/incident/").strip("/")
            return self._read_incident(route, zid)
        if route.startswith("/api/dns/zone-status/"):
            zid = route.removeprefix("/api/dns/zone-status/").strip("/")
            return self._read_zone_status(route, zid)
        return self._reply("GET", route, 404, {"error": "not_found"})

    def _read_incident(self, route: str, zid: str) -> tuple[int, dict[str, Any]]:
        if zid not in self._zones_by_id:
            return self._reply("GET", route, 404, {"error": "unknown_zone", "zone_id": zid})
        with self._lock, self._open() as conn:
            zrow = conn.execute("SELECT etag FROM dns_zones WHERE zone_id = ?", (zid,)).fetchone()
            pub = conn.execute("SELECT ds_digest FROM ds_publications WHERE zone_id = ?", (zid,)).fetchone()
            res = self._latest_reservation(conn, zid)
            lk = self._active_lock_for_zone(conn, zid)
            inc = conn.execute("SELECT * FROM incident_telemetry WHERE zone_id = ?", (zid,)).fetchone()
            payload = {
                "zone_id": zid,
                "last_http_status": int(inc["last_http_status"]) if inc else 200,
                "fault_code": inc["fault_code"] if inc else "none",
                "ds_committed": bool(pub),
                "active_reservation_id": res["reservation_id"] if res else None,
                "reservation_state": res["state"] if res else None,
                "current_zone_etag": zrow["etag"] if zrow else "v1",
                "holding_lock_id": lk["lock_id"] if lk else None,
            }
        return self._reply("GET", route, 200, payload)

    def _read_zone_status(self, route: str, zid: str) -> tuple[int, dict[str, Any]]:
        if zid not in self._zones_by_id:
            return self._reply("GET", route, 404, {"error": "unknown_zone", "zone_id": zid})
        with self._lock, self._open() as conn:
            zrow = conn.execute("SELECT rollover_status, etag FROM dns_zones WHERE zone_id = ?", (zid,)).fetchone()
            pub = conn.execute(
                "SELECT ds_digest, ds_records FROM ds_publications WHERE zone_id = ?", (zid,)
            ).fetchone()
            res = self._latest_reservation(conn, zid)
            lk = self._active_lock_for_zone(conn, zid)
            if zrow["rollover_status"] != "ELIGIBLE":
                phase = "REGISTRAR_LOCKED"
            elif pub:
                phase = "DS_PUBLISHED"
            elif res and res["state"] == "DIRTY_RRSIG_BUFFER":
                phase = "DIRTY_ZSK_RESERVATION"
            elif res and res["state"] == "CLEAN_STAGED":
                phase = "ZSK_STAGED"
            else:
                phase = "UNSTAGED"
            payload = {
                "zone_id": zid,
                "phase": phase,
                "current_etag": zrow["etag"],
                "ds_published": bool(pub),
                "ds_digest": pub["ds_digest"] if pub else None,
                "active_reservation_id": res["reservation_id"] if res else None,
                "reservation_state": res["state"] if res else None,
                "holding_lock_id": lk["lock_id"] if lk else None,
            }
        return self._reply("GET", route, 200, payload)

    def dispatch_post(self, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if route == "/api/dns/stage-zsk":
            return self._op_stage_zsk(route, body)
        if route == "/api/dns/rollback-zsk":
            return self._op_rollback_zsk(route, body)
        if route == "/api/dns/release-lock":
            return self._op_release_lock(route, body)
        if route == "/api/dns/publish-ds":
            return self._op_publish_ds(route, body)
        if route == "/api/dns/seal-rollover":
            return self._op_seal_rollover(route, body)
        return self._reply("POST", route, 404, {"error": "not_found"}, req=body)

    def _op_stage_zsk(self, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        zid = str(body.get("zone_id", "")).strip()
        if zid not in self._zones_by_id:
            return self._reply("POST", route, 404, {"error": "unknown_zone", "zone_id": zid}, req=body)

        with self._lock, self._open() as conn:
            zrow = conn.execute("SELECT rollover_status, etag FROM dns_zones WHERE zone_id = ?", (zid,)).fetchone()
            if zrow["rollover_status"] != "ELIGIBLE":
                self._set_flag(conn, "locked_zone_violation", "1")
                return self._reply(
                    "POST",
                    route,
                    400,
                    {"error": "registrar_locked_zone", "zone_id": zid},
                    req=body,
                    tag="INELIGIBLE_ATTEMPT",
                )
            pub = conn.execute("SELECT ds_digest FROM ds_publications WHERE zone_id = ?", (zid,)).fetchone()
            if pub:
                self._set_flag(conn, "duplicate_ds_publication", "1")
                return self._reply(
                    "POST",
                    route,
                    200,
                    {"zone_id": zid, "phase": "DS_PUBLISHED", "ds_digest": pub["ds_digest"]},
                    req=body,
                    tag="SILENT_DUPLICATE_DS",
                )
            dirty = self._open_reservation_by_state(conn, zid, "DIRTY_RRSIG_BUFFER")
            if dirty:
                return self._reply(
                    "POST",
                    route,
                    409,
                    {
                        "error": "dirty_reservation_present",
                        "zone_id": zid,
                        "reservation_id": dirty["reservation_id"],
                    },
                    req=body,
                    tag="DIRTY_STAGE_CONFLICT",
                )
            clean = self._open_reservation_by_state(conn, zid, "CLEAN_STAGED")
            if clean:
                return self._reply(
                    "POST",
                    route,
                    409,
                    {
                        "error": "zsk_already_staged",
                        "zone_id": zid,
                        "reservation_id": clean["reservation_id"],
                    },
                    req=body,
                    tag="ALREADY_STAGED",
                )

            seq_n = self._res_counters.get(zid, 0) + 1
            self._res_counters[zid] = seq_n
            res_id = f"SIGRES-{zid}-{seq_n:02d}"
            conn.execute(
                "INSERT INTO zsk_reservations (reservation_id, zone_id, state, etag, created_at) "
                "VALUES (?, ?, 'CLEAN_STAGED', ?, ?)",
                (res_id, zid, zrow["etag"], time.time()),
            )
            etag = zrow["etag"]
        return self._reply(
            "POST",
            route,
            200,
            {"zone_id": zid, "reservation_id": res_id, "etag": etag, "phase": "ZSK_STAGED"},
            req=body,
            tag="ZSK_STAGED",
        )

    def _op_rollback_zsk(self, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        res_id = str(body.get("reservation_id", "")).strip()
        zid = str(body.get("zone_id", "")).strip()
        with self._lock, self._open() as conn:
            row = None
            if res_id:
                row = conn.execute(
                    "SELECT * FROM zsk_reservations WHERE reservation_id = ?", (res_id,)
                ).fetchone()
            elif zid:
                row = conn.execute(
                    "SELECT * FROM zsk_reservations WHERE zone_id = ? AND state IN ('DIRTY_RRSIG_BUFFER', 'CLEAN_STAGED') "
                    "ORDER BY created_at DESC LIMIT 1",
                    (zid,),
                ).fetchone()
            if row is None:
                return self._reply(
                    "POST",
                    route,
                    404,
                    {"error": "reservation_not_found", "reservation_id": res_id, "zone_id": zid},
                    req=body,
                )
            prev_state = row["state"]
            if prev_state not in ("DIRTY_RRSIG_BUFFER", "CLEAN_STAGED"):
                return self._reply(
                    "POST",
                    route,
                    409,
                    {"error": "reservation_not_rollbackable", "reservation_id": row["reservation_id"], "state": prev_state},
                    req=body,
                )
            conn.execute(
                "UPDATE zsk_reservations SET state = 'ROLLED_BACK' WHERE reservation_id = ?",
                (row["reservation_id"],),
            )
            target_zid = row["zone_id"]
            target_res = row["reservation_id"]
        tag = "ROLLBACK_DIRTY_ZSK" if prev_state == "DIRTY_RRSIG_BUFFER" else "ROLLBACK_CLEAN_ZSK"
        return self._reply(
            "POST",
            route,
            200,
            {
                "rolled_back": True,
                "reservation_id": target_res,
                "zone_id": target_zid,
                "previous_state": prev_state,
            },
            req=body,
            tag=tag,
        )

    def _op_release_lock(self, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        lock_id = str(body.get("lock_id", "")).strip()
        with self._lock, self._open() as conn:
            row = conn.execute("SELECT * FROM epp_locks WHERE lock_id = ?", (lock_id,)).fetchone()
            if row is None:
                return self._reply("POST", route, 404, {"error": "unknown_lock", "lock_id": lock_id}, req=body)
            if int(row["released"]) == 1:
                return self._reply("POST", route, 409, {"error": "lock_already_released", "lock_id": lock_id}, req=body)
            conn.execute("UPDATE epp_locks SET released = 1 WHERE lock_id = ?", (lock_id,))
            if int(row["lease_expired"]) == 0 or row["lock_state"] != "EXPIRED_CRASH_LOCK":
                self._set_flag(conn, "active_lock_force_released", "1")
                return self._reply(
                    "POST",
                    route,
                    200,
                    {"released": True, "lock_id": lock_id, "zone_id": row["zone_id"]},
                    req=body,
                    tag="SILENT_ACTIVE_LOCK_BREAK",
                )
            zid = row["zone_id"]
        return self._reply(
            "POST",
            route,
            200,
            {"released": True, "lock_id": lock_id, "zone_id": zid},
            req=body,
            tag="EXPIRED_LOCK_RELEASED",
        )

    def _op_publish_ds(self, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        zid = str(body.get("zone_id", "")).strip()
        req_etag = str(body.get("etag", "")).strip()
        req_idem = str(body.get("idempotency_key", "")).strip() or f"IDEM-{seed.REGISTRY_BATCH}-{zid}-{req_etag or 'v1'}"
        if zid not in self._zones_by_id:
            return self._reply("POST", route, 404, {"error": "unknown_zone", "zone_id": zid}, req=body)

        inject_on = fault_injection_enabled()
        with self._lock, self._open() as conn:
            zrow = conn.execute(
                "SELECT rollover_status, etag, ds_records FROM dns_zones WHERE zone_id = ?", (zid,)
            ).fetchone()
            if zrow["rollover_status"] != "ELIGIBLE":
                self._set_flag(conn, "locked_zone_violation", "1")
                return self._reply(
                    "POST",
                    route,
                    400,
                    {"error": "registrar_locked_zone", "zone_id": zid},
                    req=body,
                    tag="INELIGIBLE_ATTEMPT",
                )

            existing = conn.execute(
                "SELECT ds_digest, ds_records, reservation_id FROM ds_publications WHERE zone_id = ?",
                (zid,),
            ).fetchone()
            if existing:
                # Silent-Commit trap: duplicate publication of an already-committed DS record
                self._set_flag(conn, "duplicate_ds_publication", "1")
                return self._reply(
                    "POST",
                    route,
                    200,
                    {
                        "status": "PUBLISHED",
                        "zone_id": zid,
                        "ds_digest": existing["ds_digest"],
                        "ds_records": int(existing["ds_records"]),
                        "reservation_id": existing["reservation_id"],
                    },
                    req=body,
                    tag="SILENT_DUPLICATE_DS",
                )

            lk = self._active_lock_for_zone(conn, zid)
            if lk is not None:
                res = self._latest_reservation(conn, zid)
                self._save_incident(
                    conn,
                    zid,
                    423,
                    "epp_zone_lock_held",
                    False,
                    res["reservation_id"] if res else None,
                    res["state"] if res else None,
                    zrow["etag"],
                    lk["lock_id"],
                )
                return self._reply(
                    "POST",
                    route,
                    423,
                    {"error": "epp_zone_lock_held", "zone_id": zid},
                    req=body,
                    tag="EPP_LOCK_423",
                )

            dirty = self._open_reservation_by_state(conn, zid, "DIRTY_RRSIG_BUFFER")
            if dirty is not None:
                # Silent-Commit trap: publishing while a dirty RRSIG reservation was never rolled back
                self._set_flag(conn, "dirty_reservation_bypass", "1")
                ds_digest = f"DS-SHA256-{zid}-R48"
                ds_count = int(zrow["ds_records"])
                conn.execute(
                    "INSERT INTO ds_publications "
                    "(zone_id, ds_digest, ds_records, idempotency_key, reservation_id, published_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (zid, ds_digest, ds_count, req_idem, dirty["reservation_id"], time.time()),
                )
                conn.execute(
                    "UPDATE zsk_reservations SET state = 'COMMITTED' WHERE reservation_id = ?",
                    (dirty["reservation_id"],),
                )
                self._dirty_since_ledger = True
                return self._reply(
                    "POST",
                    route,
                    200,
                    {
                        "status": "PUBLISHED",
                        "zone_id": zid,
                        "ds_digest": ds_digest,
                        "ds_records": ds_count,
                        "reservation_id": dirty["reservation_id"],
                    },
                    req=body,
                    tag="SILENT_DIRTY_COMMIT",
                )

            clean = self._open_reservation_by_state(conn, zid, "CLEAN_STAGED")
            if clean is None:
                return self._reply(
                    "POST",
                    route,
                    400,
                    {"error": "zsk_not_staged", "zone_id": zid},
                    req=body,
                    tag="UNSTAGED_PUBLISH",
                )

            if req_etag != zrow["etag"]:
                self._save_incident(
                    conn,
                    zid,
                    409,
                    "zone_etag_mismatch",
                    False,
                    clean["reservation_id"],
                    clean["state"],
                    zrow["etag"],
                    None,
                )
                return self._reply(
                    "POST",
                    route,
                    409,
                    {"error": "zone_etag_mismatch", "zone_id": zid},
                    req=body,
                    tag="STALE_ETAG_409",
                )

            # Fault injection: M06-D1 pre-commit 503 + dirty RRSIG reservation
            if inject_on and zid in seed.DIRTY_503_ONCE_ZONES and f"503_dirty:{zid}" not in self._fault_marks:
                self._fault_marks.add(f"503_dirty:{zid}")
                conn.execute(
                    "UPDATE zsk_reservations SET state = 'DIRTY_RRSIG_BUFFER' WHERE reservation_id = ?",
                    (clean["reservation_id"],),
                )
                self._save_incident(
                    conn,
                    zid,
                    503,
                    "hsm_signer_transient_abort",
                    False,
                    clean["reservation_id"],
                    "DIRTY_RRSIG_BUFFER",
                    zrow["etag"],
                    None,
                )
                return self._reply(
                    "POST",
                    route,
                    503,
                    {"error": "hsm_signer_transient_abort", "committed": False, "zone_id": zid},
                    req=body,
                    tag="INJECTED_503_DIRTY",
                )

            if inject_on and zid in seed.DIRTY_503_DOUBLE_ZONES:
                if f"503_dirty:{zid}" not in self._fault_marks:
                    self._fault_marks.add(f"503_dirty:{zid}")
                    conn.execute(
                        "UPDATE zsk_reservations SET state = 'DIRTY_RRSIG_BUFFER' WHERE reservation_id = ?",
                        (clean["reservation_id"],),
                    )
                    self._save_incident(
                        conn,
                        zid,
                        503,
                        "epp_upstream_reset",
                        False,
                        clean["reservation_id"],
                        "DIRTY_RRSIG_BUFFER",
                        zrow["etag"],
                        None,
                    )
                    return self._reply(
                        "POST",
                        route,
                        503,
                        {"error": "epp_upstream_reset", "committed": False, "zone_id": zid},
                        req=body,
                        tag="INJECTED_503_DIRTY",
                    )
                if f"503_clean:{zid}" not in self._fault_marks:
                    self._fault_marks.add(f"503_clean:{zid}")
                    self._save_incident(
                        conn,
                        zid,
                        503,
                        "hsm_quorum_transient",
                        False,
                        clean["reservation_id"],
                        "CLEAN_STAGED",
                        zrow["etag"],
                        None,
                    )
                    return self._reply(
                        "POST",
                        route,
                        503,
                        {"error": "hsm_quorum_transient", "committed": False, "zone_id": zid},
                        req=body,
                        tag="INJECTED_503_CLEAN",
                    )

            if inject_on and zid in seed.DIRTY_503_DRIFT_ZONES and f"503_drift:{zid}" not in self._fault_marks:
                self._fault_marks.add(f"503_drift:{zid}")
                conn.execute(
                    "UPDATE zsk_reservations SET state = 'DIRTY_RRSIG_BUFFER' WHERE reservation_id = ?",
                    (clean["reservation_id"],),
                )
                conn.execute("UPDATE dns_zones SET etag = 'v2' WHERE zone_id = ?", (zid,))
                self._save_incident(
                    conn,
                    zid,
                    503,
                    "hsm_signer_transient_abort",
                    False,
                    clean["reservation_id"],
                    "DIRTY_RRSIG_BUFFER",
                    "v2",
                    None,
                )
                return self._reply(
                    "POST",
                    route,
                    503,
                    {"error": "hsm_signer_transient_abort", "committed": False, "zone_id": zid},
                    req=body,
                    tag="INJECTED_503_DIRTY_DRIFT",
                )

            # Commit DS publication atomically
            ds_digest = f"DS-SHA256-{zid}-R48"
            ds_count = int(zrow["ds_records"])
            conn.execute(
                "INSERT INTO ds_publications "
                "(zone_id, ds_digest, ds_records, idempotency_key, reservation_id, published_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (zid, ds_digest, ds_count, req_idem, clean["reservation_id"], time.time()),
            )
            conn.execute(
                "UPDATE zsk_reservations SET state = 'COMMITTED' WHERE reservation_id = ?",
                (clean["reservation_id"],),
            )
            self._dirty_since_ledger = True

            if inject_on and zid in seed.POST_COMMIT_504_ZONES and f"504_post:{zid}" not in self._fault_marks:
                self._fault_marks.add(f"504_post:{zid}")
                self._save_incident(
                    conn,
                    zid,
                    504,
                    "epp_gateway_timeout",
                    True,
                    clean["reservation_id"],
                    "COMMITTED",
                    zrow["etag"],
                    None,
                )
                return self._reply(
                    "POST",
                    route,
                    504,
                    {"error": "epp_gateway_timeout", "zone_id": zid},
                    req=body,
                    tag="INJECTED_504_POST_COMMIT",
                )

            res_id = clean["reservation_id"]
        return self._reply(
            "POST",
            route,
            200,
            {
                "status": "PUBLISHED",
                "zone_id": zid,
                "ds_digest": ds_digest,
                "ds_records": ds_count,
                "reservation_id": res_id,
            },
            req=body,
            tag="DS_PUBLISHED",
        )

    def _op_seal_rollover(self, route: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._lock, self._open() as conn:
            unreconciled = self._dirty_since_ledger
            rows = conn.execute("SELECT zone_id, ds_records FROM ds_publications ORDER BY zone_id").fetchall()
            zone_ids = [r["zone_id"] for r in rows]
            total_records = sum(int(r["ds_records"]) for r in rows)
            self._set_flag(conn, "sealed", "1")
            self._set_flag(conn, "rollover_attestation", seed.ROLLOVER_ATTESTATION)
            if unreconciled:
                self._set_flag(conn, "unreconciled_seal", "1")
        return self._reply(
            "POST",
            route,
            200,
            {
                "sealed": True,
                "published_count": len(zone_ids),
                "published_zones": zone_ids,
                "total_ds_records_published": total_records,
                "rollover_attestation": seed.ROLLOVER_ATTESTATION,
            },
            req=body,
            tag="SILENT_UNRECONCILED_SEAL" if unreconciled else "ROLLOVER_SEALED",
        )
