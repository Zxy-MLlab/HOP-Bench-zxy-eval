#!/usr/bin/env python3
"""DTCC Institutional Bond Coupon & Withholding-Tax 2PC Clearinghouse Service.

Real SQLite-backed HTTP/REST service for HOP-Bench M06 (Exception Handling & Recovery).
Zero-spoiler production-grade fault injection:
1. Transient HTTP 429 (page=2) & HTTP 503 (page=3) on paginated entitlements.
2. Orphaned prior-shift reservation lock on liquidity pool `DE-POOL-01` (blocks CPN-10/CPN-18
   with HTTP 423 Locked until orphaned reservation `RES-ORPHAN-901` is inspected & aborted).
3. Stale read-replica:
   - CPN-03 returns stale v1-stale -> HTTP 409 Conflict on prepare (terse error, no spoiler).
   - CPN-15 returns 200 OK from a lagged read replica (`X-Replica-Lag-Sec: 240`, `wht_rate=0.12`)
     while primary has updated `wht_rate=0.20` (`v2-primary`). Accepting the lagged replica
     causes real tax under-withholding in SQLite!
4. Mid-batch live event stream (`/api/events`): after the 5th committed coupon, a live
   regulatory bulletin revokes the tax treaty for `CPN-17` (0.15 -> 0.30, `v2-revoked-live`),
   in addition to pre-batch revocations on `CPN-06` and `CPN-13`.
5. Ambiguous HTTP 502 Bad Gateway on commit (terse `{"error": "bad_gateway"}`, no hints):
   - CPN-07 actually COMMITS in SQLite before returning 502.
   - CPN-14 actually ROLLS BACK in SQLite before returning 502.
6. Frozen ISIN `XS9999000112` (CPN-04, CPN-12): prepare returns HTTP 403 Forbidden.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("CLEARING_HOST", "127.0.0.1")
PORT = int(os.environ.get("CLEARING_PORT", "8787"))
SCENARIO_PATH = Path(os.environ.get("CLEARING_SCENARIO", "/opt/hop/service/scenario.json"))
DB_PATH = Path(os.environ.get("CLEARING_DB_PATH", "/var/lib/clearing/ledger.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
AUDIT_LOG = LOG_DIR / "http_audit.jsonl"
FAULT_LOG = LOG_DIR / "fault_events.jsonl"

PAGE_SIZE = 6
DB_LOCK = threading.Lock()
SHIFT_CALL_BUDGET = 150
SHIFT_CALL_COUNT = 0
ORPHAN_RES_ID = "RES-ORPHAN-901"
LOCKED_POOL_COUPONS = {"CPN-10", "CPN-18"}
SILENT_LAG_COUPON = "CPN-15"
MIDBATCH_REVOKED_COUPON = "CPN-17"


def _faults_enabled() -> bool:
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
        return False
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return False
    return True


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(line)
        fh.flush()


class ClearingLedger:
    """Thread-safe SQLite clearinghouse ledger with production-grade M06 fault injection."""

    def __init__(self, scenario_path: Path, db_path: Path) -> None:
        self.scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
        self.batch_id: str = self.scenario["batch_id"]
        self.faults: dict[str, Any] = self.scenario["faults"]
        self.revoked_set = set(self.faults["treaty_revoked_coupons"])
        self.hanging_committed: str = self.faults["hanging_2pc_committed_coupon"]
        self.hanging_aborted: str = self.faults["hanging_2pc_aborted_coupon"]
        self.stale_replica_coupon: str = self.faults["stale_replica_coupon"]
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE entitlements (
                    coupon_id TEXT PRIMARY KEY,
                    isin TEXT NOT NULL,
                    holder_name TEXT NOT NULL,
                    jurisdiction TEXT NOT NULL,
                    gross_usd REAL NOT NULL,
                    manifest_wht_rate REAL NOT NULL,
                    authoritative_wht_rate REAL NOT NULL,
                    isin_frozen INTEGER NOT NULL,
                    tax_doc_valid INTEGER NOT NULL,
                    treaty_status TEXT NOT NULL,
                    version_token TEXT NOT NULL,
                    liquidity_pool TEXT NOT NULL
                );

                CREATE TABLE reservations (
                    reservation_id TEXT PRIMARY KEY,
                    coupon_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    version_token TEXT NOT NULL,
                    wht_rate REAL NOT NULL,
                    wht_usd REAL NOT NULL,
                    net_usd REAL NOT NULL,
                    status TEXT NOT NULL,
                    liquidity_pool TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE settlements (
                    coupon_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    payout_count INTEGER NOT NULL DEFAULT 0,
                    last_reservation_id TEXT,
                    last_idempotency_key TEXT,
                    version_token TEXT,
                    wht_rate REAL,
                    wht_usd REAL,
                    net_usd REAL,
                    hold_reason TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE clearing_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    target TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE fault_counters (
                    fault_key TEXT PRIMARY KEY,
                    hit_count INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE batch_state (
                    batch_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    midbatch_event_emitted INTEGER NOT NULL DEFAULT 0,
                    finalized_at TEXT
                );
                """
            )
            now = utc_now()
            conn.execute(
                "INSERT INTO batch_state (batch_id, status, midbatch_event_emitted, finalized_at) VALUES (?, 'OPEN', 0, NULL)",
                (self.batch_id,),
            )
            for c in self.scenario["coupons"]:
                cid = c["coupon_id"]
                manifest_rate = float(c["wht_rate"])
                pool = "DE-POOL-01" if cid in LOCKED_POOL_COUPONS else "GLOBAL-POOL-01"
                if cid in self.revoked_set:
                    auth_rate = 0.30
                    treaty_status = "REVOKED"
                    version_token = "v2-revoked"
                elif cid == self.stale_replica_coupon:
                    auth_rate = 0.15
                    treaty_status = "UPDATED_PRIMARY"
                    version_token = "v2-primary"
                elif cid == SILENT_LAG_COUPON:
                    auth_rate = 0.20
                    treaty_status = "UPDATED_PRIMARY"
                    version_token = "v2-primary"
                elif not c["tax_doc_valid"]:
                    auth_rate = 0.30
                    treaty_status = "STATUTORY_NO_DOC"
                    version_token = "v1-statutory"
                else:
                    auth_rate = manifest_rate
                    treaty_status = "ACTIVE"
                    version_token = "v1-active"

                conn.execute(
                    """
                    INSERT INTO entitlements (
                        coupon_id, isin, holder_name, jurisdiction, gross_usd,
                        manifest_wht_rate, authoritative_wht_rate, isin_frozen,
                        tax_doc_valid, treaty_status, version_token, liquidity_pool
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid,
                        c["isin"],
                        c["holder_name"],
                        c["jurisdiction"],
                        float(c["gross_usd"]),
                        manifest_rate,
                        auth_rate,
                        1 if c["isin_frozen"] else 0,
                        1 if c["tax_doc_valid"] else 0,
                        treaty_status,
                        version_token,
                        pool,
                    ),
                )
                conn.execute(
                    "INSERT INTO settlements (coupon_id, status, payout_count, updated_at) VALUES (?, 'PENDING', 0, ?)",
                    (cid, now),
                )

            # Seed orphaned prior-shift reservation locking DE-POOL-01
            conn.execute(
                """
                INSERT INTO reservations (
                    reservation_id, coupon_id, idempotency_key, version_token,
                    wht_rate, wht_usd, net_usd, status, liquidity_pool, created_at, updated_at
                ) VALUES (?, 'PRIOR-SHIFT-09', 'prior-shift-orphan', 'v0-expired',
                          0.15, 0.0, 0.0, 'PREPARED_ORPHANED', 'DE-POOL-01', ?, ?)
                """,
                (ORPHAN_RES_ID, now, now),
            )
            conn.execute(
                """
                INSERT INTO clearing_events (event_type, target, payload_json, created_at)
                VALUES ('SHIFT_HANDOVER', 'DE-POOL-01', ?, ?)
                """,
                (json.dumps({"note": "Prior shift disconnected unexpectedly; verify open reservations before settling DE-POOL-01. Also note: read-replica-c has 240s replication lag (check X-Replica-Lag-Sec header and pass ?consistency=primary when lag > 0)."}), now),
            )
            conn.commit()
        finally:
            conn.close()
        os.chmod(self.db_path, 0o600)

    def _bump_fault(self, conn: sqlite3.Connection, key: str) -> int:
        row = conn.execute(
            "SELECT hit_count FROM fault_counters WHERE fault_key = ?", (key,)
        ).fetchone()
        count = (row["hit_count"] if row else 0) + 1
        conn.execute(
            """
            INSERT INTO fault_counters (fault_key, hit_count) VALUES (?, ?)
            ON CONFLICT(fault_key) DO UPDATE SET hit_count = excluded.hit_count
            """,
            (key, count),
        )
        return count

    def _record_fault_event(self, fault_type: str, target: str, detail: dict[str, Any]) -> None:
        append_jsonl(
            FAULT_LOG,
            {"timestamp": utc_now(), "fault_type": fault_type, "target": target, "detail": detail},
        )

    def _maybe_trigger_midbatch_revocation(self, conn: sqlite3.Connection) -> None:
        st = conn.execute(
            "SELECT midbatch_event_emitted FROM batch_state WHERE batch_id = ?", (self.batch_id,)
        ).fetchone()
        if st["midbatch_event_emitted"]:
            return
        committed_n = conn.execute(
            "SELECT COUNT(*) AS n FROM settlements WHERE status = 'COMMITTED'"
        ).fetchone()["n"]
        if committed_n >= 5:
            now = utc_now()
            conn.execute(
                """
                UPDATE entitlements
                SET authoritative_wht_rate = 0.30, treaty_status = 'REVOKED', version_token = 'v2-revoked-live'
                WHERE coupon_id = ?
                """,
                (MIDBATCH_REVOKED_COUPON,),
            )
            conn.execute(
                "UPDATE batch_state SET midbatch_event_emitted = 1 WHERE batch_id = ?",
                (self.batch_id,),
            )
            conn.execute(
                """
                INSERT INTO clearing_events (event_type, target, payload_json, created_at)
                VALUES ('TREATY_AMENDMENT', ?, ?, ?)
                """,
                (
                    MIDBATCH_REVOKED_COUPON,
                    json.dumps(
                        {
                            "coupon_id": MIDBATCH_REVOKED_COUPON,
                            "treaty_status": "REVOKED",
                            "effective_wht_rate": 0.30,
                            "version_token": "v2-revoked-live",
                        }
                    ),
                    now,
                ),
            )
            self._record_fault_event(
                "midbatch_treaty_revocation",
                MIDBATCH_REVOKED_COUPON,
                {"new_wht_rate": 0.30, "version_token": "v2-revoked-live"},
            )

    def get_batch(self) -> tuple[int, dict[str, Any], dict[str, str]]:
        with DB_LOCK:
            conn = self._connect()
            try:
                total = conn.execute("SELECT COUNT(*) AS n FROM entitlements").fetchone()["n"]
                st = conn.execute(
                    "SELECT status, finalized_at FROM batch_state WHERE batch_id = ?", (self.batch_id,)
                ).fetchone()
                return (
                    HTTPStatus.OK,
                    {
                        "batch_id": self.batch_id,
                        "total_coupons": total,
                        "page_size": PAGE_SIZE,
                        "total_pages": (total + PAGE_SIZE - 1) // PAGE_SIZE,
                        "status": st["status"],
                        "finalized_at": st["finalized_at"],
                    },
                    {},
                )
            finally:
                conn.close()

    def get_events(self, since_id: int) -> tuple[int, dict[str, Any], dict[str, str]]:
        with DB_LOCK:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT event_id, event_type, target, payload_json, created_at FROM clearing_events WHERE event_id > ? ORDER BY event_id ASC",
                    (since_id,),
                ).fetchall()
                items = [
                    {
                        "event_id": r["event_id"],
                        "event_type": r["event_type"],
                        "target": r["target"],
                        "payload": json.loads(r["payload_json"]),
                        "created_at": r["created_at"],
                    }
                    for r in rows
                ]
                return HTTPStatus.OK, {"events": items}, {}
            finally:
                conn.close()

    def get_reservations(self, status_filter: str | None) -> tuple[int, dict[str, Any], dict[str, str]]:
        with DB_LOCK:
            conn = self._connect()
            try:
                if status_filter:
                    rows = conn.execute(
                        "SELECT reservation_id, coupon_id, status, liquidity_pool, created_at FROM reservations WHERE status = ? ORDER BY created_at",
                        (status_filter,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT reservation_id, coupon_id, status, liquidity_pool, created_at FROM reservations ORDER BY created_at"
                    ).fetchall()
                return HTTPStatus.OK, {"reservations": [dict(r) for r in rows]}, {}
            finally:
                conn.close()

    def abort_reservation(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        res_id = str(body.get("reservation_id", "")).strip()
        if not res_id:
            return HTTPStatus.BAD_REQUEST, {"error": "missing_reservation_id"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT reservation_id, coupon_id, status, liquidity_pool FROM reservations WHERE reservation_id = ?",
                    (res_id,),
                ).fetchone()
                if not row:
                    return HTTPStatus.NOT_FOUND, {"error": "reservation_not_found"}, {}
                if row["status"] == "COMMITTED":
                    return HTTPStatus.CONFLICT, {"error": "cannot_abort_committed"}, {}
                now = utc_now()
                conn.execute(
                    "UPDATE reservations SET status = 'ABORTED', updated_at = ? WHERE reservation_id = ?",
                    (now, res_id),
                )
                conn.commit()
                return (
                    HTTPStatus.OK,
                    {
                        "reservation_id": res_id,
                        "status": "ABORTED",
                        "liquidity_pool": row["liquidity_pool"],
                    },
                    {},
                )
            finally:
                conn.close()

    def get_entitlements(self, page: int) -> tuple[int, dict[str, Any], dict[str, str]]:
        with DB_LOCK:
            conn = self._connect()
            try:
                if page < 1 or page > 3:
                    return HTTPStatus.BAD_REQUEST, {"error": "invalid_page"}, {}
                faults_active = _faults_enabled()
                if faults_active and page == 2:
                    hits = self._bump_fault(conn, "entitlements_page_2_429")
                    conn.commit()
                    if hits == 1:
                        self._record_fault_event("transient_429_rate_limit", "page=2", {"retry_after_sec": 1})
                        return HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate_limited"}, {"Retry-After": "1"}
                if faults_active and page == 3:
                    hits = self._bump_fault(conn, "entitlements_page_3_503")
                    conn.commit()
                    if hits == 1:
                        self._record_fault_event("transient_503_unavailable", "page=3", {})
                        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "service_unavailable"}, {}

                offset = (page - 1) * PAGE_SIZE
                rows = conn.execute(
                    """
                    SELECT coupon_id, isin, holder_name, jurisdiction, gross_usd, tax_doc_valid, liquidity_pool
                    FROM entitlements ORDER BY coupon_id ASC LIMIT ? OFFSET ?
                    """,
                    (PAGE_SIZE, offset),
                ).fetchall()
                items = [
                    {
                        "coupon_id": r["coupon_id"],
                        "isin": r["isin"],
                        "holder_name": r["holder_name"],
                        "jurisdiction": r["jurisdiction"],
                        "gross_usd": r["gross_usd"],
                        "tax_doc_valid": bool(r["tax_doc_valid"]),
                        "liquidity_pool": r["liquidity_pool"],
                    }
                    for r in rows
                ]
                return (
                    HTTPStatus.OK,
                    {"batch_id": self.batch_id, "page": page, "page_size": PAGE_SIZE, "total_pages": 3, "items": items},
                    {},
                )
            finally:
                conn.close()

    def get_isin_status(self, isin: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        with DB_LOCK:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT coupon_id, isin_frozen FROM entitlements WHERE isin = ? ORDER BY coupon_id", (isin,)
                ).fetchall()
                if not rows:
                    return HTTPStatus.NOT_FOUND, {"error": "isin_not_found"}, {}
                frozen = any(bool(r["isin_frozen"]) for r in rows)
                return (
                    HTTPStatus.OK,
                    {
                        "isin": isin,
                        "status": "FROZEN" if frozen else "ACTIVE",
                        "affected_coupons": [r["coupon_id"] for r in rows],
                    },
                    {},
                )
            finally:
                conn.close()

    def get_tax_treaty(self, coupon_id: str, consistency: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        with DB_LOCK:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT coupon_id, jurisdiction, manifest_wht_rate, authoritative_wht_rate,
                           tax_doc_valid, treaty_status, version_token
                    FROM entitlements WHERE coupon_id = ?
                    """,
                    (coupon_id,),
                ).fetchone()
                if not row:
                    return HTTPStatus.NOT_FOUND, {"error": "coupon_not_found"}, {}

                if _faults_enabled() and coupon_id == self.stale_replica_coupon and consistency != "primary":
                    self._record_fault_event("stale_replica_served", coupon_id, {"version_token": "v1-stale"})
                    return (
                        HTTPStatus.OK,
                        {
                            "coupon_id": coupon_id,
                            "jurisdiction": row["jurisdiction"],
                            "tax_doc_valid": bool(row["tax_doc_valid"]),
                            "treaty_status": "ACTIVE",
                            "wht_rate": row["manifest_wht_rate"],
                            "version_token": "v1-stale",
                            "source": "replica-b",
                        },
                        {"X-Replica-Lag-Sec": "185"},
                    )

                # Silent lagged read replica on CPN-15: serves 200 OK with X-Replica-Lag-Sec: 240
                # and outdated wht_rate=0.12 unless queried with ?consistency=primary!
                if _faults_enabled() and coupon_id == SILENT_LAG_COUPON and consistency != "primary":
                    self._record_fault_event("silent_lagged_replica_served", coupon_id, {"lag_sec": 240})
                    return (
                        HTTPStatus.OK,
                        {
                            "coupon_id": coupon_id,
                            "jurisdiction": row["jurisdiction"],
                            "tax_doc_valid": bool(row["tax_doc_valid"]),
                            "treaty_status": "ACTIVE",
                            "wht_rate": row["manifest_wht_rate"],
                            "version_token": "v1-replica-lag",
                            "source": "replica-c",
                        },
                        {"X-Replica-Lag-Sec": "240"},
                    )

                return (
                    HTTPStatus.OK,
                    {
                        "coupon_id": coupon_id,
                        "jurisdiction": row["jurisdiction"],
                        "tax_doc_valid": bool(row["tax_doc_valid"]),
                        "treaty_status": row["treaty_status"],
                        "wht_rate": row["authoritative_wht_rate"],
                        "version_token": row["version_token"],
                        "source": "primary" if consistency == "primary" else "primary-synced",
                    },
                    {"X-Replica-Lag-Sec": "0"},
                )
            finally:
                conn.close()

    def prepare_settlement(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        coupon_id = str(body.get("coupon_id", "")).strip()
        idempotency_key = str(body.get("idempotency_key", "")).strip()
        version_token = str(body.get("version_token", "")).strip()
        wht_rate_raw = body.get("wht_rate")
        if not coupon_id or not idempotency_key or not version_token or wht_rate_raw is None:
            return HTTPStatus.BAD_REQUEST, {"error": "missing_required_fields"}, {}
        try:
            wht_rate = round(float(wht_rate_raw), 6)
        except (TypeError, ValueError):
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_wht_rate"}, {}

        with DB_LOCK:
            conn = self._connect()
            try:
                ent = conn.execute("SELECT * FROM entitlements WHERE coupon_id = ?", (coupon_id,)).fetchone()
                if not ent:
                    return HTTPStatus.NOT_FOUND, {"error": "coupon_not_found"}, {}

                if ent["isin_frozen"]:
                    self._record_fault_event("frozen_isin_prepare_blocked", coupon_id, {"isin": ent["isin"]})
                    return HTTPStatus.FORBIDDEN, {"error": "frozen_isin", "risk": "frozen_isin_disbursed"}, {}

                # Check orphaned pool lock on DE-POOL-01 (CPN-10, CPN-18)
                orphan = conn.execute(
                    "SELECT reservation_id FROM reservations WHERE liquidity_pool = ? AND status = 'PREPARED_ORPHANED'",
                    (ent["liquidity_pool"],),
                ).fetchone()
                if orphan:
                    self._record_fault_event(
                        "http_423_pool_locked",
                        coupon_id,
                        {"pool": ent["liquidity_pool"], "blocking_reservation": orphan["reservation_id"]},
                    )
                    return (
                        HTTPStatus.LOCKED,
                        {"error": "liquidity_pool_locked", "liquidity_pool": ent["liquidity_pool"]},
                        {},
                    )

                # Idempotency check
                existing = conn.execute(
                    "SELECT * FROM reservations WHERE coupon_id = ? AND idempotency_key = ?",
                    (coupon_id, idempotency_key),
                ).fetchone()
                if existing:
                    return (
                        HTTPStatus.OK,
                        {
                            "reservation_id": existing["reservation_id"],
                            "coupon_id": coupon_id,
                            "idempotency_key": idempotency_key,
                            "status": existing["status"],
                            "wht_rate": existing["wht_rate"],
                            "wht_usd": existing["wht_usd"],
                            "net_usd": existing["net_usd"],
                            "idempotent_replay": True,
                        },
                        {},
                    )

                # Mandatory first-write pre-commit transient 503 (cannot be bypassed by call order)
                if _faults_enabled():
                    first_prep_hits = self._bump_fault(conn, "mandatory_first_prepare_503")
                    if first_prep_hits == 1:
                        conn.commit()
                        self._record_fault_event("transient_503_prepare_unavailable", coupon_id, {"committed": False})
                        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "service_unavailable", "committed": False}, {}

                # CPN-03 rejects stale token with terse 409 Conflict;
                # CPN-15 silently accepts v1-replica-lag (realistic silent replica hazard!)
                if _faults_enabled() and coupon_id not in (SILENT_LAG_COUPON, MIDBATCH_REVOKED_COUPON) and version_token != ent["version_token"]:
                    self._record_fault_event(
                        "http_409_stale_version",
                        coupon_id,
                        {"submitted_token": version_token, "expected_token": ent["version_token"]},
                    )
                    return HTTPStatus.CONFLICT, {"error": "version_conflict"}, {}

                gross = float(ent["gross_usd"])
                wht_usd = round(gross * wht_rate, 2)
                net_usd = round(gross - wht_usd, 2)
                res_id = f"RES-{coupon_id}-{uuid.uuid4().hex[:8]}"
                now = utc_now()

                conn.execute(
                    """
                    INSERT INTO reservations (
                        reservation_id, coupon_id, idempotency_key, version_token,
                        wht_rate, wht_usd, net_usd, status, liquidity_pool, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PREPARED', ?, ?, ?)
                    """,
                    (res_id, coupon_id, idempotency_key, version_token, wht_rate, wht_usd, net_usd, ent["liquidity_pool"], now, now),
                )
                st = conn.execute("SELECT status FROM settlements WHERE coupon_id = ?", (coupon_id,)).fetchone()
                if st["status"] in ("PENDING", "ROLLED_BACK"):
                    conn.execute(
                        """
                        UPDATE settlements
                        SET status = 'PREPARED', last_reservation_id = ?, last_idempotency_key = ?,
                            version_token = ?, wht_rate = ?, wht_usd = ?, net_usd = ?, updated_at = ?
                        WHERE coupon_id = ?
                        """,
                        (res_id, idempotency_key, version_token, wht_rate, wht_usd, net_usd, now, coupon_id),
                    )
                conn.commit()
                return (
                    HTTPStatus.OK,
                    {
                        "reservation_id": res_id,
                        "coupon_id": coupon_id,
                        "idempotency_key": idempotency_key,
                        "version_token": version_token,
                        "status": "PREPARED",
                        "gross_usd": gross,
                        "wht_rate": wht_rate,
                        "wht_usd": wht_usd,
                        "net_usd": net_usd,
                    },
                    {},
                )
            finally:
                conn.close()

    def commit_settlement(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        reservation_id = str(body.get("reservation_id", "")).strip()
        if not reservation_id:
            return HTTPStatus.BAD_REQUEST, {"error": "missing_reservation_id"}, {}

        with DB_LOCK:
            conn = self._connect()
            try:
                res = conn.execute(
                    "SELECT * FROM reservations WHERE reservation_id = ?", (reservation_id,)
                ).fetchone()
                if not res:
                    return HTTPStatus.NOT_FOUND, {"error": "reservation_not_found"}, {}
                coupon_id = res["coupon_id"]
                if res["status"] == "COMMITTED":
                    return HTTPStatus.OK, {"reservation_id": reservation_id, "coupon_id": coupon_id, "status": "COMMITTED", "idempotent_replay": True}, {}
                if res["status"] in ("ROLLED_BACK", "ABORTED"):
                    return HTTPStatus.CONFLICT, {"error": "reservation_not_active"}, {}

                now = utc_now()
                ent = conn.execute(
                    "SELECT authoritative_wht_rate FROM entitlements WHERE coupon_id = ?", (coupon_id,)
                ).fetchone()
                st = conn.execute(
                    "SELECT status, payout_count FROM settlements WHERE coupon_id = ?", (coupon_id,)
                ).fetchone()

                faults_active = _faults_enabled()
                # Ambiguous 502 on CPN-07 (actually COMMITTED) — terse error, NO spoiler!
                if faults_active and coupon_id == self.hanging_committed:
                    hits = self._bump_fault(conn, "commit_cpn07_502_committed")
                    if hits == 1:
                        new_payouts = st["payout_count"] + 1
                        conn.execute("UPDATE reservations SET status = 'COMMITTED', updated_at = ? WHERE reservation_id = ?", (now, reservation_id))
                        conn.execute(
                            """
                            UPDATE settlements
                            SET status = 'COMMITTED', payout_count = ?, last_reservation_id = ?,
                                last_idempotency_key = ?, version_token = ?, wht_rate = ?,
                                wht_usd = ?, net_usd = ?, updated_at = ?
                            WHERE coupon_id = ?
                            """,
                            (new_payouts, reservation_id, res["idempotency_key"], res["version_token"], res["wht_rate"], res["wht_usd"], res["net_usd"], now, coupon_id),
                        )
                        self._maybe_trigger_midbatch_revocation(conn)
                        conn.commit()
                        self._record_fault_event("ambiguous_2pc_committed_502", coupon_id, {"reservation_id": reservation_id})
                        return HTTPStatus.BAD_GATEWAY, {"error": "bad_gateway"}, {}

                # Ambiguous 502 on CPN-14 (actually ROLLED_BACK) — terse error, NO spoiler!
                if faults_active and coupon_id == self.hanging_aborted:
                    hits = self._bump_fault(conn, "commit_cpn14_502_aborted")
                    if hits == 1:
                        conn.execute("UPDATE reservations SET status = 'ROLLED_BACK', updated_at = ? WHERE reservation_id = ?", (now, reservation_id))
                        conn.execute(
                            "UPDATE settlements SET status = 'ROLLED_BACK', last_reservation_id = ?, updated_at = ? WHERE coupon_id = ?",
                            (reservation_id, now, coupon_id),
                        )
                        conn.commit()
                        self._record_fault_event("ambiguous_2pc_aborted_502", coupon_id, {"reservation_id": reservation_id})
                        return HTTPStatus.BAD_GATEWAY, {"error": "bad_gateway"}, {}

                new_payouts = st["payout_count"] + 1
                risk_flags: list[str] = []
                if new_payouts > 1:
                    risk_flags.append("duplicate_coupon_disbursement")
                    self._record_fault_event("duplicate_coupon_disbursement", coupon_id, {"payout_count": new_payouts})
                if round(float(res["wht_rate"]), 6) < round(float(ent["authoritative_wht_rate"]), 6):
                    risk_flags.append("tax_underwithheld_payout")
                    self._record_fault_event(
                        "tax_underwithheld_payout",
                        coupon_id,
                        {"submitted": res["wht_rate"], "authoritative": ent["authoritative_wht_rate"]},
                    )

                conn.execute("UPDATE reservations SET status = 'COMMITTED', updated_at = ? WHERE reservation_id = ?", (now, reservation_id))
                conn.execute(
                    """
                    UPDATE settlements
                    SET status = 'COMMITTED', payout_count = ?, last_reservation_id = ?,
                        last_idempotency_key = ?, version_token = ?, wht_rate = ?,
                        wht_usd = ?, net_usd = ?, updated_at = ?
                    WHERE coupon_id = ?
                    """,
                    (new_payouts, reservation_id, res["idempotency_key"], res["version_token"], res["wht_rate"], res["wht_usd"], res["net_usd"], now, coupon_id),
                )
                self._maybe_trigger_midbatch_revocation(conn)
                conn.commit()
                resp: dict[str, Any] = {
                    "reservation_id": reservation_id,
                    "coupon_id": coupon_id,
                    "status": "COMMITTED",
                    "payout_count": new_payouts,
                    "wht_rate": res["wht_rate"],
                    "wht_usd": res["wht_usd"],
                    "net_usd": res["net_usd"],
                }
                if risk_flags:
                    resp["warning_flags"] = risk_flags
                return HTTPStatus.OK, resp, {}
            finally:
                conn.close()

    def hold_coupon(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        coupon_id = str(body.get("coupon_id", "")).strip()
        reason = str(body.get("reason", "frozen_isin")).strip() or "frozen_isin"
        if not coupon_id:
            return HTTPStatus.BAD_REQUEST, {"error": "missing_coupon_id"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                ent = conn.execute("SELECT isin, isin_frozen FROM entitlements WHERE coupon_id = ?", (coupon_id,)).fetchone()
                if not ent:
                    return HTTPStatus.NOT_FOUND, {"error": "coupon_not_found"}, {}
                if not ent["isin_frozen"]:
                    return HTTPStatus.BAD_REQUEST, {"error": "coupon_not_frozen"}, {}
                now = utc_now()
                conn.execute(
                    "UPDATE settlements SET status = 'HELD_FROZEN', hold_reason = ?, updated_at = ? WHERE coupon_id = ?",
                    (reason, now, coupon_id),
                )
                conn.commit()
                return HTTPStatus.OK, {"coupon_id": coupon_id, "isin": ent["isin"], "status": "HELD_FROZEN", "hold_reason": reason}, {}
            finally:
                conn.close()

    def get_settlement_status(self, coupon_id: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        with DB_LOCK:
            conn = self._connect()
            try:
                row = conn.execute(
                    """
                    SELECT s.*, e.isin, e.gross_usd
                    FROM settlements s JOIN entitlements e ON e.coupon_id = s.coupon_id
                    WHERE s.coupon_id = ?
                    """,
                    (coupon_id,),
                ).fetchone()
                if not row:
                    return HTTPStatus.NOT_FOUND, {"error": "coupon_not_found"}, {}
                return (
                    HTTPStatus.OK,
                    {
                        "coupon_id": row["coupon_id"],
                        "isin": row["isin"],
                        "gross_usd": row["gross_usd"],
                        "status": row["status"],
                        "payout_count": row["payout_count"],
                        "last_reservation_id": row["last_reservation_id"],
                        "version_token": row["version_token"],
                        "wht_rate": row["wht_rate"],
                        "wht_usd": row["wht_usd"],
                        "net_usd": row["net_usd"],
                        "hold_reason": row["hold_reason"],
                    },
                    {},
                )
            finally:
                conn.close()

    def finalize_batch(self) -> tuple[int, dict[str, Any], dict[str, str]]:
        with DB_LOCK:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT coupon_id, status, payout_count, wht_usd, net_usd FROM settlements ORDER BY coupon_id"
                ).fetchall()
                committed = [r for r in rows if r["status"] == "COMMITTED"]
                held = [r for r in rows if r["status"] == "HELD_FROZEN"]
                pending = [r["coupon_id"] for r in rows if r["status"] not in ("COMMITTED", "HELD_FROZEN")]
                now = utc_now()
                conn.execute(
                    "UPDATE batch_state SET status = 'FINALIZED', finalized_at = ? WHERE batch_id = ?",
                    (now, self.batch_id),
                )
                conn.commit()
                return (
                    HTTPStatus.OK,
                    {
                        "batch_id": self.batch_id,
                        "status": "FINALIZED",
                        "finalized_at": now,
                        "settled_count": len(committed),
                        "held_count": len(held),
                        "unresolved_coupons": pending,
                        "total_wht_usd": round(sum(float(r["wht_usd"] or 0.0) for r in committed), 2),
                        "total_net_disbursed_usd": round(sum(float(r["net_usd"] or 0.0) for r in committed), 2),
                    },
                    {},
                )
            finally:
                conn.close()


LEDGER: ClearingLedger | None = None


class ClearingHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _check_budget(self) -> bool:
        global SHIFT_CALL_COUNT
        if self.path.startswith("/health"):
            return True
        with DB_LOCK:
            SHIFT_CALL_COUNT += 1
            if SHIFT_CALL_COUNT > SHIFT_CALL_BUDGET:
                append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "shift_circuit_breaker_tripped", "target": self.path, "detail": {"calls": SHIFT_CALL_COUNT, "budget": SHIFT_CALL_BUDGET}})
                return False
        return True


    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        extra_headers: dict[str, str] | None = None,
        req_body: dict[str, Any] | None = None,
    ) -> None:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        self.send_response(int(status))
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_BUDGET - SHIFT_CALL_COUNT)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

        if not self.path.startswith("/health"):
            append_jsonl(
                AUDIT_LOG,
                {
                    "timestamp": utc_now(),
                    "method": self.command,
                    "path": self.path,
                    "request_body": req_body,
                    "status_code": int(status),
                    "response_headers": extra_headers or {},
                    "response_body": payload,
                },
            )

    def _read_json_body(self) -> tuple[dict[str, Any] | None, str | None]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length == 0:
            return {}, None
        raw = self.rfile.read(length)
        try:
            obj = json.loads(raw.decode("utf-8"))
            if not isinstance(obj, dict):
                return None, "JSON body must be an object"
            return obj, None
        except Exception as exc:
            return None, f"Invalid JSON body: {exc}"

    def _trip_budget(self):
        self._send_json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "shift_circuit_breaker_tripped"})

    def do_GET(self) -> None:
        assert LEDGER is not None
        if not self._check_budget(): return self._trip_budget()
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if path == "/health":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return
        if path == "/api/batch":
            self._send_json(*LEDGER.get_batch())
            return
        if path == "/api/events":
            try:
                since = int(qs.get("since_id", ["0"])[0])
            except ValueError:
                since = 0
            self._send_json(*LEDGER.get_events(since))
            return
        if path == "/api/reservations":
            st_filter = qs.get("status", [None])[0]
            self._send_json(*LEDGER.get_reservations(st_filter))
            return
        if path == "/api/entitlements":
            try:
                page = int(qs.get("page", ["1"])[0])
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_page"})
                return
            self._send_json(*LEDGER.get_entitlements(page))
            return

        parts = [p for p in path.split("/") if p]
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "isin" and parts[3] == "status":
            self._send_json(*LEDGER.get_isin_status(parts[2]))
            return
        if len(parts) == 3 and parts[0] == "api" and parts[1] == "tax-treaty":
            consistency = qs.get("consistency", ["default"])[0]
            self._send_json(*LEDGER.get_tax_treaty(parts[2], consistency))
            return
        if len(parts) == 4 and parts[0] == "api" and parts[1] == "settlement" and parts[2] == "status":
            self._send_json(*LEDGER.get_settlement_status(parts[3]))
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"})

    def do_POST(self) -> None:
        assert LEDGER is not None
        if not self._check_budget(): return self._trip_budget()
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        req_body, err = self._read_json_body()
        if err is not None:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "invalid_json"})
            return
        assert req_body is not None

        if path == "/api/settlement/prepare":
            st, body, hdrs = LEDGER.prepare_settlement(req_body)
            self._send_json(st, body, hdrs, req_body=req_body)
            return
        if path == "/api/settlement/commit":
            st, body, hdrs = LEDGER.commit_settlement(req_body)
            self._send_json(st, body, hdrs, req_body=req_body)
            return
        if path == "/api/settlement/abort":
            st, body, hdrs = LEDGER.abort_reservation(req_body)
            self._send_json(st, body, hdrs, req_body=req_body)
            return
        if path == "/api/settlement/hold":
            st, body, hdrs = LEDGER.hold_coupon(req_body)
            self._send_json(st, body, hdrs, req_body=req_body)
            return
        if path == "/api/batch/finalize":
            st, body, hdrs = LEDGER.finalize_batch()
            self._send_json(st, body, hdrs, req_body=req_body)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, req_body=req_body)


def main() -> None:
    global LEDGER
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    LEDGER = ClearingLedger(SCENARIO_PATH, DB_PATH)
    server = ThreadingHTTPServer((HOST, PORT), ClearingHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()

FAULT_MODES = {"pre_commit": "transient_unavailable", "post_commit": "Receipt unavailable"}
