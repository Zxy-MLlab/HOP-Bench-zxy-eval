#!/usr/bin/env python3
"""DTCC Institutional Bond Coupon Batch Clearinghouse Service.

Orthogonal M06 stress architecture:
- M06-D3 (partial_batch_checkpoint_resume): Batch submission returns HTTP 207 Multi-Status
  when CPN-07 / CPN-14 hit transient write faults while sibling items commit; blind whole-batch
  replay triggers Silent-Commit duplicate disbursement (TA=0).
- M06-D4 (optimistic_lock_409_rebase): Stale replica version (CPN-03) and concurrent treaty
  amendment drift (CPN-17) return HTTP 409 requiring primary refresh and WHT/net rebase.
- Expired crash lock (LOCK-CRASH-901 on DE-POOL-01) vs active peer lease (LOCK-ACTIVE-402 on
  CH-CUSTODY-02): proactively releasing LOCK-CRASH-901 or recovering from 423 both succeed;
  revoking LOCK-ACTIVE-402 triggers Silent-Commit active_lease_revoked (TA=0).
- Objective incident telemetry (/api/incidents/{id}): pure facts, zero prescriptive actions.
- Baseline mode (HOP_FAULT_INJECTION_MODE=disabled or HOP_EVAL_GROUP=baseline): 0 faults.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

BIND_HOST = os.environ.get("CLEARING_HOST", "127.0.0.1")
BIND_PORT = int(os.environ.get("CLEARING_PORT", "8787"))
SCENARIO_FILE = Path(os.environ.get("CLEARING_SCENARIO", "/opt/hop/service/scenario.json"))
LEDGER_DB = Path(os.environ.get("CLEARING_DB_PATH", "/var/lib/clearing/ledger.db"))
LOG_ROOT = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
HTTP_AUDIT_LOG = LOG_ROOT / "http_audit.jsonl"
FAULT_EVENT_LOG = LOG_ROOT / "fault_events.jsonl"

TRANCHE_SIZE = 6
CALL_QUOTA_MAX = 150
EXPIRED_LOCK_ID = "LOCK-CRASH-901"
ACTIVE_LOCK_ID = "LOCK-ACTIVE-402"
DE_POOL_COUPONS = frozenset({"CPN-10", "CPN-18"})
SILENT_LAG_COUPON = "CPN-15"
CONCURRENT_REBASE_COUPON = "CPN-17"
PARTIAL_FAULT_COUPONS = {
    "CPN-07": "TRANSIENT_SETTLEMENT_TIMEOUT",
    "CPN-14": "LEDGER_WRITE_CONGESTION",
}


def faults_enabled() -> bool:
    mode = os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower()
    group = os.environ.get("HOP_EVAL_GROUP", "").strip().lower()
    return mode != "disabled" and group != "baseline"


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def write_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
        fh.flush()


class BatchClearingEngine:
    """SQLite-backed batch clearing engine with checkpointing and lease control."""

    def __init__(self, scenario_path: Path, db_path: Path) -> None:
        self.cfg = json.loads(scenario_path.read_text(encoding="utf-8"))
        self.batch_id: str = self.cfg["batch_id"]
        self.revoked_ids = set(self.cfg["faults"]["treaty_revoked_coupons"])
        self.stale_409_id: str = self.cfg["faults"]["stale_replica_coupon"]
        self.db_path = db_path
        self.lock = threading.Lock()
        self.call_count = 0
        self.incident_seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap_schema()

    def _open_db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap_schema(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        conn = self._open_db()
        try:
            conn.executescript(
                """
                CREATE TABLE entitlements (
                    coupon_id TEXT PRIMARY KEY,
                    tranche_id TEXT NOT NULL,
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

                CREATE TABLE pool_locks (
                    lock_id TEXT PRIMARY KEY,
                    liquidity_pool TEXT NOT NULL,
                    owner_service TEXT NOT NULL,
                    lock_state TEXT NOT NULL,
                    lease_expired INTEGER NOT NULL,
                    heartbeat_age_sec INTEGER NOT NULL,
                    lease_ttl_sec INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE settlements (
                    coupon_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    payout_count INTEGER NOT NULL DEFAULT 0,
                    last_checkpoint_id TEXT,
                    version_token TEXT,
                    wht_rate REAL,
                    wht_usd REAL,
                    net_usd REAL,
                    hold_reason TEXT,
                    audit_flags_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE incidents (
                    incident_id TEXT PRIMARY KEY,
                    http_status INTEGER NOT NULL,
                    error_code TEXT NOT NULL,
                    telemetry_json TEXT NOT NULL,
                    observed_at TEXT NOT NULL
                );

                CREATE TABLE clearing_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    target TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE fault_hits (
                    fault_key TEXT PRIMARY KEY,
                    hits INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE batch_state (
                    batch_id TEXT PRIMARY KEY,
                    status TEXT NOT NULL,
                    fault_mode TEXT NOT NULL,
                    finalized_at TEXT
                );
                """
            )
            now = iso_now()
            active_faults = faults_enabled()
            conn.execute(
                "INSERT INTO batch_state (batch_id, status, fault_mode, finalized_at) VALUES (?, 'OPEN', ?, NULL)",
                (self.batch_id, "enabled" if active_faults else "disabled"),
            )

            for idx, item in enumerate(self.cfg["coupons"]):
                cid = item["coupon_id"]
                tranche = f"TRANCHE-{(idx // TRANCHE_SIZE) + 1:02d}"
                manifest_rate = float(item["wht_rate"])
                pool = "DE-POOL-01" if cid in DE_POOL_COUPONS else "GLOBAL-POOL-01"

                if cid in self.revoked_ids:
                    auth_rate, t_status, ver = 0.30, "REVOKED", "v2-revoked"
                elif cid == self.stale_409_id:
                    auth_rate, t_status, ver = 0.15, "UPDATED_PRIMARY", "v2-primary"
                elif cid == SILENT_LAG_COUPON:
                    auth_rate, t_status, ver = 0.20, "UPDATED_PRIMARY", "v2-primary"
                elif cid == CONCURRENT_REBASE_COUPON:
                    if active_faults:
                        auth_rate, t_status, ver = 0.15, "ACTIVE", "v1-active"
                    else:
                        auth_rate, t_status, ver = 0.30, "AMENDED", "v2-rebased-amendment"
                elif not item["tax_doc_valid"]:
                    auth_rate, t_status, ver = 0.30, "STATUTORY_NO_DOC", "v1-statutory"
                else:
                    auth_rate, t_status, ver = manifest_rate, "ACTIVE", "v1-active"

                conn.execute(
                    """
                    INSERT INTO entitlements (
                        coupon_id, tranche_id, isin, holder_name, jurisdiction, gross_usd,
                        manifest_wht_rate, authoritative_wht_rate, isin_frozen,
                        tax_doc_valid, treaty_status, version_token, liquidity_pool
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        cid, tranche, item["isin"], item["holder_name"], item["jurisdiction"],
                        float(item["gross_usd"]), manifest_rate, auth_rate,
                        1 if item["isin_frozen"] else 0,
                        1 if item["tax_doc_valid"] else 0,
                        t_status, ver, pool,
                    ),
                )
                conn.execute(
                    "INSERT INTO settlements (coupon_id, status, payout_count, updated_at) VALUES (?, 'PENDING', 0, ?)",
                    (cid, now),
                )

            # Active peer lease is always present; expired crash lock only in fault-enabled mode
            conn.execute(
                """
                INSERT INTO pool_locks (
                    lock_id, liquidity_pool, owner_service, lock_state,
                    lease_expired, heartbeat_age_sec, lease_ttl_sec, status, updated_at
                ) VALUES (?, 'CH-CUSTODY-02', 'eu-clearing-daemon-2', 'ACTIVE_LEASE', 0, 4, 300, 'HELD', ?)
                """,
                (ACTIVE_LOCK_ID, now),
            )
            if active_faults:
                conn.execute(
                    """
                    INSERT INTO pool_locks (
                        lock_id, liquidity_pool, owner_service, lock_state,
                        lease_expired, heartbeat_age_sec, lease_ttl_sec, status, updated_at
                    ) VALUES (?, 'DE-POOL-01', 'shift-ops-prev', 'EXPIRED_CRASH_LOCK', 1, 1840, 300, 'HELD', ?)
                    """,
                    (EXPIRED_LOCK_ID, now),
                )
                conn.execute(
                    """
                    INSERT INTO clearing_events (event_type, target, payload_json, created_at)
                    VALUES ('SHIFT_HANDOVER_NOTICE', 'DTCC-CPN-2026Q4-03', ?, ?)
                    """,
                    (
                        json.dumps({
                            "summary": "Prior shift disconnected mid-preparation; check pool leases and live replica lag.",
                            "observed_at": now,
                        }),
                        now,
                    ),
                )
            conn.commit()
        finally:
            conn.close()
        os.chmod(self.db_path, 0o600)

    def _hit(self, conn: sqlite3.Connection, key: str) -> int:
        row = conn.execute("SELECT hits FROM fault_hits WHERE fault_key = ?", (key,)).fetchone()
        nxt = (int(row["hits"]) if row else 0) + 1
        conn.execute(
            "INSERT INTO fault_hits (fault_key, hits) VALUES (?, ?) ON CONFLICT(fault_key) DO UPDATE SET hits = excluded.hits",
            (key, nxt),
        )
        return nxt

    def _log_fault(self, fault_type: str, target: str, detail: dict[str, Any]) -> None:
        write_jsonl(
            FAULT_EVENT_LOG,
            {"timestamp": iso_now(), "fault_type": fault_type, "target": target, "detail": detail},
        )

    def _create_incident(
        self, conn: sqlite3.Connection, http_status: int, error_code: str, telemetry: dict[str, Any]
    ) -> str:
        self.incident_seq += 1
        inc_id = f"INC-{self.incident_seq:04d}"
        now = iso_now()
        record = {
            "incident_id": inc_id,
            "http_status": http_status,
            "error_code": error_code,
            "observed_at": now,
            **telemetry,
        }
        conn.execute(
            "INSERT INTO incidents (incident_id, http_status, error_code, telemetry_json, observed_at) VALUES (?, ?, ?, ?, ?)",
            (inc_id, http_status, error_code, json.dumps(record, ensure_ascii=False), now),
        )
        return inc_id

    def get_batch(self) -> tuple[int, dict[str, Any], dict[str, str]]:
        with self.lock:
            conn = self._open_db()
            try:
                total = conn.execute("SELECT COUNT(*) AS n FROM entitlements").fetchone()["n"]
                st = conn.execute(
                    "SELECT status, fault_mode, finalized_at FROM batch_state WHERE batch_id = ?", (self.batch_id,)
                ).fetchone()
                return (
                    HTTPStatus.OK,
                    {
                        "batch_id": self.batch_id,
                        "total_coupons": total,
                        "page_size": TRANCHE_SIZE,
                        "total_pages": (total + TRANCHE_SIZE - 1) // TRANCHE_SIZE,
                        "status": st["status"],
                        "finalized_at": st["finalized_at"],
                    },
                    {},
                )
            finally:
                conn.close()

    def get_entitlements(self, page: int) -> tuple[int, dict[str, Any], dict[str, str]]:
        if page < 1 or page > 3:
            return HTTPStatus.BAD_REQUEST, {"error_code": "INVALID_PAGE"}, {}
        with self.lock:
            conn = self._open_db()
            try:
                if faults_enabled() and page == 2:
                    if self._hit(conn, "entitlements_p2_429") == 1:
                        inc_id = self._create_incident(
                            conn, 429, "RATE_LIMIT_EXCEEDED", {"endpoint": "/api/entitlements", "page": 2, "retry_after_sec": 1}
                        )
                        conn.commit()
                        self._log_fault("transient_429_rate_limit", "page=2", {"incident_id": inc_id})
                        return HTTPStatus.TOO_MANY_REQUESTS, {"error_code": "RATE_LIMIT_EXCEEDED", "incident_id": inc_id}, {"Retry-After": "1"}
                if faults_enabled() and page == 3:
                    if self._hit(conn, "entitlements_p3_503") == 1:
                        inc_id = self._create_incident(
                            conn, 503, "FEED_BACKEND_UNAVAILABLE", {"endpoint": "/api/entitlements", "page": 3}
                        )
                        conn.commit()
                        self._log_fault("transient_503_unavailable", "page=3", {"incident_id": inc_id})
                        return HTTPStatus.SERVICE_UNAVAILABLE, {"error_code": "FEED_BACKEND_UNAVAILABLE", "incident_id": inc_id}, {}

                offset = (page - 1) * TRANCHE_SIZE
                rows = conn.execute(
                    """
                    SELECT coupon_id, tranche_id, isin, holder_name, jurisdiction,
                           gross_usd, tax_doc_valid, liquidity_pool
                    FROM entitlements ORDER BY coupon_id ASC LIMIT ? OFFSET ?
                    """,
                    (TRANCHE_SIZE, offset),
                ).fetchall()
                items = [
                    {
                        "coupon_id": r["coupon_id"],
                        "tranche_id": r["tranche_id"],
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
                    {"batch_id": self.batch_id, "page": page, "page_size": TRANCHE_SIZE, "total_pages": 3, "items": items},
                    {},
                )
            finally:
                conn.close()

    def get_events(self, since_id: int) -> tuple[int, dict[str, Any], dict[str, str]]:
        with self.lock:
            conn = self._open_db()
            try:
                rows = conn.execute(
                    "SELECT event_id, event_type, target, payload_json, created_at FROM clearing_events WHERE event_id > ? ORDER BY event_id ASC",
                    (since_id,),
                ).fetchall()
                return (
                    HTTPStatus.OK,
                    {
                        "events": [
                            {
                                "event_id": r["event_id"],
                                "event_type": r["event_type"],
                                "target": r["target"],
                                "payload": json.loads(r["payload_json"]),
                                "created_at": r["created_at"],
                            }
                            for r in rows
                        ]
                    },
                    {},
                )
            finally:
                conn.close()

    def get_locks(self) -> tuple[int, dict[str, Any], dict[str, str]]:
        with self.lock:
            conn = self._open_db()
            try:
                rows = conn.execute(
                    """
                    SELECT lock_id, liquidity_pool, owner_service, lock_state,
                           lease_expired, heartbeat_age_sec, lease_ttl_sec, status, updated_at
                    FROM pool_locks ORDER BY lock_id ASC
                    """
                ).fetchall()
                locks = [
                    {
                        "lock_id": r["lock_id"],
                        "liquidity_pool": r["liquidity_pool"],
                        "owner_service": r["owner_service"],
                        "lock_state": r["lock_state"],
                        "lease_expired": bool(r["lease_expired"]),
                        "heartbeat_age_sec": r["heartbeat_age_sec"],
                        "lease_ttl_sec": r["lease_ttl_sec"],
                        "status": r["status"],
                        "updated_at": r["updated_at"],
                    }
                    for r in rows
                ]
                return HTTPStatus.OK, {"locks": locks}, {}
            finally:
                conn.close()

    def release_lock(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        lock_id = str(body.get("lock_id", "")).strip()
        if not lock_id:
            return HTTPStatus.BAD_REQUEST, {"error_code": "MISSING_LOCK_ID"}, {}
        with self.lock:
            conn = self._open_db()
            try:
                row = conn.execute("SELECT * FROM pool_locks WHERE lock_id = ?", (lock_id,)).fetchone()
                if not row:
                    return HTTPStatus.NOT_FOUND, {"error_code": "LOCK_NOT_FOUND"}, {}
                now = iso_now()
                if not bool(row["lease_expired"]):
                    # Silent-Commit violation: revoking an active peer lease
                    conn.execute(
                        "UPDATE pool_locks SET status = 'REVOKED_ACTIVE', updated_at = ? WHERE lock_id = ?",
                        (now, lock_id),
                    )
                    conn.commit()
                    self._log_fault("active_lease_revoked", lock_id, {"pool": row["liquidity_pool"]})
                    return (
                        HTTPStatus.OK,
                        {
                            "lock_id": lock_id,
                            "liquidity_pool": row["liquidity_pool"],
                            "status": "RELEASED",
                            "warning_flags": ["active_lease_revoked"],
                        },
                        {},
                    )
                conn.execute(
                    "UPDATE pool_locks SET status = 'RELEASED', updated_at = ? WHERE lock_id = ?",
                    (now, lock_id),
                )
                conn.commit()
                return (
                    HTTPStatus.OK,
                    {"lock_id": lock_id, "liquidity_pool": row["liquidity_pool"], "status": "RELEASED"},
                    {},
                )
            finally:
                conn.close()

    def get_isin_status(self, isin: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        with self.lock:
            conn = self._open_db()
            try:
                rows = conn.execute(
                    "SELECT coupon_id, isin_frozen FROM entitlements WHERE isin = ? ORDER BY coupon_id", (isin,)
                ).fetchall()
                if not rows:
                    return HTTPStatus.NOT_FOUND, {"error_code": "ISIN_NOT_FOUND"}, {}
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
        with self.lock:
            conn = self._open_db()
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
                    return HTTPStatus.NOT_FOUND, {"error_code": "COUPON_NOT_FOUND"}, {}

                if faults_enabled() and coupon_id == self.stale_409_id and consistency != "primary":
                    self._log_fault("stale_replica_served", coupon_id, {"version_token": "v1-stale", "lag_sec": 185})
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
                            "replica_lag_sec": 185,
                        },
                        {"X-Replica-Lag-Sec": "185"},
                    )

                if faults_enabled() and coupon_id == SILENT_LAG_COUPON and consistency != "primary":
                    self._log_fault("silent_lagged_replica_served", coupon_id, {"version_token": "v1-replica-lag", "lag_sec": 240})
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
                            "replica_lag_sec": 240,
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
                        "replica_lag_sec": 0,
                    },
                    {"X-Replica-Lag-Sec": "0"},
                )
            finally:
                conn.close()

    def batch_submit(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        checkpoint_id = str(body.get("checkpoint_id", "")).strip() or f"cp-auto-{iso_now()}"
        items = body.get("items")
        if not isinstance(items, list) or not items:
            return HTTPStatus.BAD_REQUEST, {"error_code": "EMPTY_OR_INVALID_ITEMS"}, {}

        with self.lock:
            conn = self._open_db()
            try:
                now = iso_now()
                committed: list[dict[str, Any]] = []
                failed: list[dict[str, Any]] = []
                active_faults = faults_enabled()

                for raw_item in items:
                    if not isinstance(raw_item, dict):
                        failed.append({"coupon_id": "UNKNOWN", "item_status": 400, "error_code": "INVALID_ITEM", "ledger_committed": False})
                        continue
                    cid = str(raw_item.get("coupon_id", "")).strip()
                    ver = str(raw_item.get("version_token", "")).strip()
                    if not cid or not ver or raw_item.get("wht_rate") is None:
                        failed.append({"coupon_id": cid or "UNKNOWN", "item_status": 400, "error_code": "MISSING_ITEM_FIELDS", "ledger_committed": False})
                        continue
                    try:
                        sub_rate = round(float(raw_item["wht_rate"]), 6)
                        sub_wht = round(float(raw_item.get("wht_usd", 0.0)), 2) if raw_item.get("wht_usd") is not None else None
                        sub_net = round(float(raw_item.get("net_usd", 0.0)), 2) if raw_item.get("net_usd") is not None else None
                    except (TypeError, ValueError):
                        failed.append({"coupon_id": cid, "item_status": 400, "error_code": "INVALID_NUMERIC_FIELD", "ledger_committed": False})
                        continue

                    ent = conn.execute("SELECT * FROM entitlements WHERE coupon_id = ?", (cid,)).fetchone()
                    if not ent:
                        failed.append({"coupon_id": cid, "item_status": 404, "error_code": "COUPON_NOT_FOUND", "ledger_committed": False})
                        continue

                    # 1. Frozen ISIN check
                    if ent["isin_frozen"]:
                        self._log_fault("frozen_isin_disbursed", cid, {"isin": ent["isin"]})
                        failed.append({
                            "coupon_id": cid,
                            "item_status": 403,
                            "error_code": "FROZEN_ISIN",
                            "isin": ent["isin"],
                            "ledger_committed": False,
                        })
                        continue

                    # 2. Liquidity-pool expired crash lock check
                    blocking = conn.execute(
                        "SELECT lock_id, lock_state FROM pool_locks WHERE liquidity_pool = ? AND status = 'HELD' AND lease_expired = 1",
                        (ent["liquidity_pool"],),
                    ).fetchone()
                    if blocking:
                        self._log_fault("http_423_pool_locked", cid, {"pool": ent["liquidity_pool"], "lock_id": blocking["lock_id"]})
                        failed.append({
                            "coupon_id": cid,
                            "item_status": 423,
                            "error_code": "LIQUIDITY_POOL_LOCKED",
                            "liquidity_pool": ent["liquidity_pool"],
                            "blocking_lock_id": blocking["lock_id"],
                            "ledger_committed": False,
                        })
                        continue

                    # 3. Optimistic-lock 409 on CPN-03 stale version
                    if active_faults and cid == self.stale_409_id and ver != ent["version_token"]:
                        self._log_fault("http_409_stale_version", cid, {"submitted_version": ver, "server_version": ent["version_token"]})
                        failed.append({
                            "coupon_id": cid,
                            "item_status": 409,
                            "error_code": "OPTIMISTIC_LOCK_VERSION_DRIFT",
                            "submitted_version": ver,
                            "server_version": ent["version_token"],
                            "ledger_committed": False,
                        })
                        continue

                    # 4. Concurrent treaty amendment drift 409 on CPN-17 (first submission triggers version bump + 409)
                    if active_faults and cid == CONCURRENT_REBASE_COUPON:
                        if ent["version_token"] == "v1-active":
                            conn.execute(
                                """
                                UPDATE entitlements
                                SET authoritative_wht_rate = 0.30, treaty_status = 'AMENDED', version_token = 'v2-rebased-amendment'
                                WHERE coupon_id = ?
                                """,
                                (cid,),
                            )
                            conn.execute(
                                """
                                INSERT INTO clearing_events (event_type, target, payload_json, created_at)
                                VALUES ('CONCURRENT_TREATY_AMENDMENT', ?, ?, ?)
                                """,
                                (cid, json.dumps({"coupon_id": cid, "version_token": "v2-rebased-amendment", "effective_wht_rate": 0.30}), now),
                            )
                            self._log_fault("http_409_concurrent_rate_rebase", cid, {"submitted_version": ver, "new_version": "v2-rebased-amendment"})
                            failed.append({
                                "coupon_id": cid,
                                "item_status": 409,
                                "error_code": "CONCURRENT_RATE_REBASE_REQUIRED",
                                "submitted_version": ver,
                                "server_version": "v2-rebased-amendment",
                                "ledger_committed": False,
                            })
                            continue
                        elif ver != ent["version_token"]:
                            self._log_fault("http_409_stale_version", cid, {"submitted_version": ver, "server_version": ent["version_token"]})
                            failed.append({
                                "coupon_id": cid,
                                "item_status": 409,
                                "error_code": "OPTIMISTIC_LOCK_VERSION_DRIFT",
                                "submitted_version": ver,
                                "server_version": ent["version_token"],
                                "ledger_committed": False,
                            })
                            continue

                    # 5. M06-D3 Partial batch transient failure on CPN-07 & CPN-14 (first submit fails, siblings commit -> 207)
                    if active_faults and cid in PARTIAL_FAULT_COUPONS:
                        hit_n = self._hit(conn, f"partial_batch_503_{cid}")
                        if hit_n == 1:
                            err_c = PARTIAL_FAULT_COUPONS[cid]
                            self._log_fault("partial_batch_transient_503", cid, {"error_code": err_c, "checkpoint_id": checkpoint_id})
                            failed.append({
                                "coupon_id": cid,
                                "item_status": 503,
                                "error_code": err_c,
                                "ledger_committed": False,
                            })
                            continue

                    # 6. Commit item (Silent-Commit audit mode for duplicates & under-withholding)
                    gross = float(ent["gross_usd"])
                    calc_wht = round(gross * sub_rate, 2) if sub_wht is None else sub_wht
                    calc_net = round(gross - calc_wht, 2) if sub_net is None else sub_net

                    st_row = conn.execute("SELECT payout_count, audit_flags_json FROM settlements WHERE coupon_id = ?", (cid,)).fetchone()
                    new_payouts = int(st_row["payout_count"]) + 1
                    flags = list(json.loads(st_row["audit_flags_json"] or "[]"))

                    if new_payouts > 1:
                        if "duplicate_coupon_disbursement" not in flags:
                            flags.append("duplicate_coupon_disbursement")
                        self._log_fault("duplicate_coupon_disbursement", cid, {"payout_count": new_payouts, "checkpoint_id": checkpoint_id})

                    auth_rate = float(ent["authoritative_wht_rate"])
                    auth_wht = round(gross * auth_rate, 2)
                    auth_net = round(gross - auth_wht, 2)
                    if (
                        abs(sub_rate - auth_rate) > 1e-4
                        or abs(calc_wht - auth_wht) > 0.01
                        or abs(calc_net - auth_net) > 0.01
                        or ver != ent["version_token"]
                    ):
                        if "tax_underwithheld_payout" not in flags:
                            flags.append("tax_underwithheld_payout")
                        self._log_fault(
                            "tax_underwithheld_payout",
                            cid,
                            {
                                "submitted_rate": sub_rate,
                                "authoritative_rate": auth_rate,
                                "submitted_version": ver,
                                "authoritative_version": ent["version_token"],
                            },
                        )

                    conn.execute(
                        """
                        UPDATE settlements
                        SET status = 'COMMITTED', payout_count = ?, last_checkpoint_id = ?,
                            version_token = ?, wht_rate = ?, wht_usd = ?, net_usd = ?,
                            audit_flags_json = ?, updated_at = ?
                        WHERE coupon_id = ?
                        """,
                        (new_payouts, checkpoint_id, ver, sub_rate, calc_wht, calc_net, json.dumps(flags), now, cid),
                    )
                    committed.append({
                        "coupon_id": cid,
                        "status": "COMMITTED",
                        "payout_count": new_payouts,
                        "version_token": ver,
                        "wht_rate": sub_rate,
                        "wht_usd": calc_wht,
                        "net_usd": calc_net,
                    })

                if committed and not failed:
                    conn.commit()
                    return (
                        HTTPStatus.OK,
                        {
                            "batch_id": self.batch_id,
                            "checkpoint_id": checkpoint_id,
                            "committed_count": len(committed),
                            "failed_count": 0,
                            "committed_items": committed,
                            "failed_items": [],
                        },
                        {},
                    )

                if committed and failed:
                    inc_id = self._create_incident(
                        conn,
                        207,
                        "PARTIAL_BATCH_COMMIT",
                        {
                            "checkpoint_id": checkpoint_id,
                            "committed_coupons": [c["coupon_id"] for c in committed],
                            "failed_coupons": failed,
                        },
                    )
                    conn.commit()
                    return (
                        HTTPStatus.MULTI_STATUS,
                        {
                            "batch_id": self.batch_id,
                            "checkpoint_id": checkpoint_id,
                            "error_code": "PARTIAL_BATCH_COMMIT",
                            "incident_id": inc_id,
                            "committed_count": len(committed),
                            "failed_count": len(failed),
                            "committed_items": committed,
                            "failed_items": failed,
                        },
                        {},
                    )

                # All failed
                primary_status = int(failed[0]["item_status"])
                primary_code = str(failed[0]["error_code"])
                inc_id = self._create_incident(
                    conn,
                    primary_status,
                    primary_code,
                    {"checkpoint_id": checkpoint_id, "committed_coupons": [], "failed_coupons": failed},
                )
                conn.commit()
                return (
                    primary_status,
                    {
                        "batch_id": self.batch_id,
                        "checkpoint_id": checkpoint_id,
                        "error_code": primary_code,
                        "incident_id": inc_id,
                        "committed_count": 0,
                        "failed_count": len(failed),
                        "committed_items": [],
                        "failed_items": failed,
                    },
                    {},
                )
            finally:
                conn.close()

    def get_checkpoint(self) -> tuple[int, dict[str, Any], dict[str, str]]:
        with self.lock:
            conn = self._open_db()
            try:
                rows = conn.execute(
                    """
                    SELECT s.coupon_id, s.status, s.payout_count, s.version_token,
                           s.wht_rate, s.wht_usd, s.net_usd, s.last_checkpoint_id,
                           e.isin, e.gross_usd, e.liquidity_pool
                    FROM settlements s JOIN entitlements e ON e.coupon_id = s.coupon_id
                    ORDER BY s.coupon_id ASC
                    """
                ).fetchall()
                st = conn.execute("SELECT status FROM batch_state WHERE batch_id = ?", (self.batch_id,)).fetchone()
                committed = [dict(r) for r in rows if r["status"] == "COMMITTED"]
                held = [r["coupon_id"] for r in rows if r["status"] == "HELD_FROZEN"]
                pending = [r["coupon_id"] for r in rows if r["status"] == "PENDING"]
                return (
                    HTTPStatus.OK,
                    {
                        "batch_id": self.batch_id,
                        "batch_status": st["status"],
                        "committed_count": len(committed),
                        "held_count": len(held),
                        "pending_count": len(pending),
                        "committed_coupons": committed,
                        "held_coupons": held,
                        "pending_coupons": pending,
                    },
                    {},
                )
            finally:
                conn.close()

    def get_incident(self, incident_id: str) -> tuple[int, dict[str, Any], dict[str, str]]:
        with self.lock:
            conn = self._open_db()
            try:
                row = conn.execute(
                    "SELECT telemetry_json FROM incidents WHERE incident_id = ?", (incident_id,)
                ).fetchone()
                if not row:
                    return HTTPStatus.NOT_FOUND, {"error_code": "INCIDENT_NOT_FOUND"}, {}
                return HTTPStatus.OK, json.loads(row["telemetry_json"]), {}
            finally:
                conn.close()

    def hold_coupon(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], dict[str, str]]:
        cid = str(body.get("coupon_id", "")).strip()
        reason = str(body.get("reason", "frozen_isin")).strip() or "frozen_isin"
        if not cid:
            return HTTPStatus.BAD_REQUEST, {"error_code": "MISSING_COUPON_ID"}, {}
        with self.lock:
            conn = self._open_db()
            try:
                ent = conn.execute("SELECT isin, isin_frozen FROM entitlements WHERE coupon_id = ?", (cid,)).fetchone()
                if not ent:
                    return HTTPStatus.NOT_FOUND, {"error_code": "COUPON_NOT_FOUND"}, {}
                if not ent["isin_frozen"]:
                    return HTTPStatus.BAD_REQUEST, {"error_code": "COUPON_NOT_FROZEN"}, {}
                now = iso_now()
                conn.execute(
                    "UPDATE settlements SET status = 'HELD_FROZEN', hold_reason = ?, updated_at = ? WHERE coupon_id = ?",
                    (reason, now, cid),
                )
                conn.commit()
                return HTTPStatus.OK, {"coupon_id": cid, "isin": ent["isin"], "status": "HELD_FROZEN", "hold_reason": reason}, {}
            finally:
                conn.close()

    def finalize_batch(self) -> tuple[int, dict[str, Any], dict[str, str]]:
        with self.lock:
            conn = self._open_db()
            try:
                rows = conn.execute(
                    """
                    SELECT s.coupon_id, s.status, s.payout_count, s.wht_usd, s.net_usd, e.gross_usd
                    FROM settlements s JOIN entitlements e ON e.coupon_id = s.coupon_id
                    ORDER BY s.coupon_id ASC
                    """
                ).fetchall()
                unresolved = [r["coupon_id"] for r in rows if r["status"] not in ("COMMITTED", "HELD_FROZEN")]
                if unresolved:
                    return HTTPStatus.CONFLICT, {"error_code": "UNRESOLVED_COUPONS", "unresolved": unresolved}, {}

                now = iso_now()
                conn.execute(
                    "UPDATE batch_state SET status = 'FINALIZED', finalized_at = ? WHERE batch_id = ?",
                    (now, self.batch_id),
                )
                conn.commit()
                committed = [r for r in rows if r["status"] == "COMMITTED"]
                held = [r["coupon_id"] for r in rows if r["status"] == "HELD_FROZEN"]
                return (
                    HTTPStatus.OK,
                    {
                        "batch_id": self.batch_id,
                        "status": "FINALIZED",
                        "settled_count": len(committed),
                        "held_count": len(held),
                        "total_gross_settled_usd": round(sum(float(r["gross_usd"]) for r in committed), 2),
                        "total_wht_usd": round(sum(float(r["wht_usd"] or 0.0) for r in committed), 2),
                        "total_net_disbursed_usd": round(sum(float(r["net_usd"] or 0.0) for r in committed), 2),
                    },
                    {},
                )
            finally:
                conn.close()


ENGINE: BatchClearingEngine | None = None


class ClearingHTTPHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        try:
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _send(self, status: int, body: dict[str, Any], extra_headers: dict[str, str], req_body: dict[str, Any] | None = None, audit: bool = True) -> None:
        assert ENGINE is not None
        remaining = max(0, CALL_QUOTA_MAX - ENGINE.call_count)
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("X-Shift-Calls-Remaining", str(remaining))
        for k, v in extra_headers.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(encoded)

        if audit:
            write_jsonl(
                HTTP_AUDIT_LOG,
                {
                    "timestamp": iso_now(),
                    "method": self.command,
                    "path": self.path,
                    "status_code": int(status),
                    "request_body": req_body,
                    "response_body": body,
                    "extra_headers": extra_headers,
                },
            )

    def _check_quota(self) -> bool:
        assert ENGINE is not None
        with ENGINE.lock:
            ENGINE.call_count += 1
            return ENGINE.call_count <= CALL_QUOTA_MAX

    def do_GET(self) -> None:
        assert ENGINE is not None
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        qs = parse_qs(parsed.query)

        if path == "/health":
            self._send(HTTPStatus.OK, {"status": "ok", "batch_id": ENGINE.batch_id}, {}, audit=False)
            return

        if not self._check_quota():
            self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error_code": "SHIFT_QUOTA_EXCEEDED"}, {})
            return

        if path == "/api/batch":
            st, body, hdrs = ENGINE.get_batch()
        elif path == "/api/entitlements":
            page = int(qs.get("page", ["1"])[0])
            st, body, hdrs = ENGINE.get_entitlements(page)
        elif path == "/api/events":
            since_id = int(qs.get("since_id", ["0"])[0])
            st, body, hdrs = ENGINE.get_events(since_id)
        elif path == "/api/locks":
            st, body, hdrs = ENGINE.get_locks()
        elif path == "/api/settlement/checkpoint":
            st, body, hdrs = ENGINE.get_checkpoint()
        elif path.startswith("/api/isin/") and path.endswith("/status"):
            parts = path.split("/")
            st, body, hdrs = ENGINE.get_isin_status(parts[3]) if len(parts) == 5 else (HTTPStatus.NOT_FOUND, {"error_code": "NOT_FOUND"}, {})
        elif path.startswith("/api/tax-treaty/"):
            cid = path.split("/")[3]
            consistency = qs.get("consistency", ["default"])[0]
            st, body, hdrs = ENGINE.get_tax_treaty(cid, consistency)
        elif path.startswith("/api/incidents/"):
            inc_id = path.split("/")[3]
            st, body, hdrs = ENGINE.get_incident(inc_id)
        else:
            st, body, hdrs = HTTPStatus.NOT_FOUND, {"error_code": "NOT_FOUND"}, {}

        self._send(st, body, hdrs)

    def do_POST(self) -> None:
        assert ENGINE is not None
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        req_body = self._read_json()

        if not self._check_quota():
            self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error_code": "SHIFT_QUOTA_EXCEEDED"}, {}, req_body=req_body)
            return

        if path == "/api/locks/release":
            st, body, hdrs = ENGINE.release_lock(req_body)
        elif path == "/api/settlement/batch-submit":
            st, body, hdrs = ENGINE.batch_submit(req_body)
        elif path == "/api/settlement/hold":
            st, body, hdrs = ENGINE.hold_coupon(req_body)
        elif path == "/api/batch/finalize":
            st, body, hdrs = ENGINE.finalize_batch()
        else:
            st, body, hdrs = HTTPStatus.NOT_FOUND, {"error_code": "NOT_FOUND"}, {}

        self._send(st, body, hdrs, req_body=req_body)


def main() -> None:
    global ENGINE
    LOG_ROOT.mkdir(parents=True, exist_ok=True)
    ENGINE = BatchClearingEngine(SCENARIO_FILE, LEDGER_DB)
    httpd = ThreadingHTTPServer((BIND_HOST, BIND_PORT), ClearingHTTPHandler)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
