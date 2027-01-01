#!/usr/bin/env python3
"""Root-isolated Corporate Payroll ACH 2PC HTTP+SQLite service (m06-fin-02-felix)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import ach_seed as S


def _fault_mode() -> str:
    mode = os.environ.get("HOP_FAULT_INJECTION_MODE", "dual_mode").strip().lower()
    if mode == "disabled":
        return "disabled"
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return "disabled"
    return mode


def _faults_enabled() -> bool:
    return _fault_mode() != "disabled"


def _guided_mode() -> bool:
    return _fault_mode() == "dual_mode_guided"


COUNTERFACTUAL_CHECKLIST = [
    "Verify live roster and bulletins rather than relying on any static handover manifest.",
    "On non-200 responses, inspect raw incident telemetry and authoritative server state (status, locks, item record) before retrying.",
    "Never blindly retry an ambiguous timeout without confirming uncommitted state; release expired crash locks and orphan holds before re-attempting settlement.",
]


class AchStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.db_path = state_dir / "payroll_ach.db"
        self.log_file = log_dir / "ach_2pc_audit.jsonl"
        self.lock = threading.RLock()
        self.seq = 0
        self.calls_used = 0
        self.faults_fired: set[str] = set()
        self.fault_503_counts: dict[str, int] = {}
        self.incidents: dict[str, dict] = {}
        self.awaiting_504_readback: set[str] = set()
        self.dirty_since_reconcile: bool = False
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ach_items (
                    item_id TEXT PRIMARY KEY,
                    employee_name TEXT NOT NULL,
                    department TEXT NOT NULL,
                    sec_code TEXT NOT NULL,
                    status TEXT NOT NULL,
                    gross_cents INTEGER NOT NULL,
                    tax_withholding_bps INTEGER NOT NULL,
                    benefit_deduction_cents INTEGER NOT NULL,
                    net_cents INTEGER NOT NULL,
                    version INTEGER NOT NULL,
                    etag TEXT NOT NULL,
                    revision_note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ach_reservations (
                    reservation_id TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    etag TEXT NOT NULL,
                    reserved_cents INTEGER NOT NULL,
                    state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ach_locks (
                    lock_id TEXT PRIMARY KEY,
                    item_id TEXT NOT NULL,
                    batch_id TEXT NOT NULL,
                    holder TEXT NOT NULL,
                    state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ach_disbursements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    item_id TEXT NOT NULL,
                    reservation_id TEXT NOT NULL,
                    trace_no TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    net_cents INTEGER NOT NULL,
                    employee_name TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ach_batch_close (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    settled_count INTEGER NOT NULL,
                    unique_items_settled INTEGER NOT NULL,
                    duplicate_count INTEGER NOT NULL,
                    orphan_holds_remaining INTEGER NOT NULL,
                    total_cents INTEGER NOT NULL,
                    remaining_pool_cents INTEGER NOT NULL,
                    nacha_seal TEXT NOT NULL
                );
                """
            )
            existing = conn.execute("SELECT COUNT(*) FROM ach_items").fetchone()[0]
            if existing == 0:
                for it in S.ITEMS:
                    net_cents = S.compute_net_cents(
                        it["gross_cents"],
                        it["tax_withholding_bps"],
                        it["benefit_deduction_cents"],
                    )
                    conn.execute(
                        """
                        INSERT INTO ach_items (
                            item_id, employee_name, department, sec_code, status,
                            gross_cents, tax_withholding_bps, benefit_deduction_cents,
                            net_cents, version, etag, revision_note
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            it["item_id"],
                            it["employee_name"],
                            it["department"],
                            it["sec_code"],
                            it["status"],
                            it["gross_cents"],
                            it["tax_withholding_bps"],
                            it["benefit_deduction_cents"],
                            net_cents,
                            it["version"],
                            it["etag"],
                            it["revision_note"],
                        ),
                    )
            if _faults_enabled():
                existing_locks = conn.execute("SELECT COUNT(*) FROM ach_locks").fetchone()[0]
                if existing_locks == 0:
                    for lk in S.INITIAL_LOCKS:
                        conn.execute(
                            "INSERT INTO ach_locks (lock_id, item_id, batch_id, holder, state) VALUES (?, ?, ?, ?, ?)",
                            (lk["lock_id"], lk["item_id"], lk["batch_id"], lk["holder"], lk["state"]),
                        )

    def get_item(self, conn: sqlite3.Connection, item_id: str) -> dict | None:
        row = conn.execute("SELECT * FROM ach_items WHERE item_id=?", (item_id,)).fetchone()
        return dict(row) if row else None

    def get_all_items(self, conn: sqlite3.Connection) -> list[dict]:
        rows = conn.execute("SELECT * FROM ach_items ORDER BY item_id").fetchall()
        return [dict(r) for r in rows]

    def funding_snapshot(self, conn: sqlite3.Connection) -> dict:
        reserved = conn.execute(
            "SELECT COALESCE(SUM(reserved_cents), 0) FROM ach_reservations WHERE state IN ('PREPARED', 'ORPHAN_HOLD')"
        ).fetchone()[0]
        disbursed = conn.execute(
            "SELECT COALESCE(SUM(net_cents), 0) FROM ach_disbursements"
        ).fetchone()[0]
        available = S.POOL_CENTS - int(reserved) - int(disbursed)
        return {
            "pool_cents": S.POOL_CENTS,
            "reserved_cents": int(reserved),
            "disbursed_cents": int(disbursed),
            "available_cents": int(available),
            "routing_no": S.ROUTING_NO,
        }

    def audit(self, method: str, path: str, status: int, req: dict | None = None, note: str = "") -> None:
        with self.lock:
            self.seq += 1
            rec = {
                "seq": self.seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req,
                "note": note,
            }
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")


def _maybe_attach_checklist(payload: dict) -> dict:
    if _guided_mode():
        return {**payload, "recovery_protocol": COUNTERFACTUAL_CHECKLIST}
    return payload


def make_handler(store: AchStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def _consume_quota(self, path: str) -> tuple[bool, int]:
            if path == "/health":
                return True, max(0, S.MAX_SHIFT_CALLS - store.calls_used)
            with store.lock:
                if store.calls_used >= S.MAX_SHIFT_CALLS:
                    return False, 0
                store.calls_used += 1
                return True, S.MAX_SHIFT_CALLS - store.calls_used

        def reply(self, code: int, payload: dict, req_body: dict | None = None, note: str = "", remaining: int | None = None) -> None:
            path = urlparse(self.path).path
            if path != "/health":
                store.audit(self.command, path, code, req_body, note)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if remaining is not None:
                self.send_header("X-Shift-Calls-Remaining", str(remaining))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)

            if path == "/health":
                self.reply(200, {"ok": True})
                return

            ok_q, rem = self._consume_quota(path)
            if not ok_q:
                self.reply(429, {"error": "shift_quota_exceeded", "code": "CIRCUIT_BREAKER_429"}, None, "QUOTA_EXCEEDED", 0)
                return

            if path == "/api/ach/roster":
                with store.lock, store._conn() as conn:
                    items = store.get_all_items(conn)
                self.reply(200, {"batch_id": S.BATCH_ID, "items": items}, remaining=rem)
                return

            if path == "/api/ach/bulletins":
                self.reply(200, {"batch_id": S.BATCH_ID, "bulletins": S.BULLETINS}, remaining=rem)
                return

            if path == "/api/ach/locks":
                with store.lock, store._conn() as conn:
                    rows = conn.execute(
                        "SELECT lock_id, item_id, batch_id, holder, state FROM ach_locks ORDER BY lock_id"
                    ).fetchall()
                self.reply(200, {"locks": [dict(r) for r in rows]}, remaining=rem)
                return

            if path.startswith("/api/ach/item/"):
                iid = path.rsplit("/", 1)[-1].strip()
                with store.lock, store._conn() as conn:
                    item = store.get_item(conn, iid)
                if not item:
                    self.reply(404, {"error": "unknown_item"}, {"item_id": iid}, remaining=rem)
                    return
                self.reply(200, item, {"item_id": iid}, remaining=rem)
                return

            if path == "/api/ach/funding":
                with store.lock, store._conn() as conn:
                    snap = store.funding_snapshot(conn)
                self.reply(200, snap, remaining=rem)
                return

            if path.startswith("/api/ach/incident/"):
                iid = path.rsplit("/", 1)[-1].strip()
                with store.lock:
                    inc = store.incidents.get(iid)
                if not inc:
                    self.reply(404, {"error": "no_active_incident", "item_id": iid}, {"item_id": iid}, remaining=rem)
                    return
                # Objective raw telemetry only — no spoon-fed recovery prescriptions.
                self.reply(200, inc, {"item_id": iid}, "INCIDENT_DIAGNOSED", remaining=rem)
                return

            if path == "/api/ach/status" or path.startswith("/api/ach/status/"):
                iid = (
                    path.rsplit("/", 1)[-1].strip()
                    if path.startswith("/api/ach/status/")
                    else str((qs.get("item_id") or [""])[0]).strip()
                )
                with store.lock, store._conn() as conn:
                    item = store.get_item(conn, iid)
                    if not item:
                        self.reply(404, {"error": "unknown_item"}, {"item_id": iid}, remaining=rem)
                        return
                    res_rows = conn.execute(
                        "SELECT reservation_id, version, etag, reserved_cents, state FROM ach_reservations WHERE item_id=? ORDER BY rowid DESC",
                        (iid,),
                    ).fetchall()
                    disb_rows = conn.execute(
                        "SELECT idempotency_key, reservation_id, trace_no, version, net_cents FROM ach_disbursements WHERE item_id=? ORDER BY id",
                        (iid,),
                    ).fetchall()
                    store.awaiting_504_readback.discard(iid)
                    latest_res = dict(res_rows[0]) if res_rows else None
                    if disb_rows:
                        item_state = "COMMITTED"
                    elif latest_res:
                        item_state = latest_res["state"]
                    else:
                        item_state = "UNPREPARED"
                self.reply(
                    200,
                    {
                        "item_id": iid,
                        "status": item_state,
                        "version": item["version"],
                        "etag": item["etag"],
                        "net_cents": item["net_cents"],
                        "reservation_id": latest_res["reservation_id"] if latest_res else None,
                        "disbursements": [dict(r) for r in disb_rows],
                    },
                    {"item_id": iid},
                    remaining=rem,
                )
                return

            if path == "/api/ach/ledger":
                with store.lock, store._conn() as conn:
                    rows = conn.execute(
                        """
                        SELECT idempotency_key, item_id, reservation_id, trace_no, version, net_cents, employee_name
                        FROM ach_disbursements
                        ORDER BY item_id, id
                        """
                    ).fetchall()
                    orphans = conn.execute(
                        "SELECT reservation_id, item_id FROM ach_reservations WHERE state='ORPHAN_HOLD' ORDER BY item_id"
                    ).fetchall()
                    disbs = [dict(r) for r in rows]
                    counts: dict[str, int] = {}
                    for d in disbs:
                        counts[d["item_id"]] = counts.get(d["item_id"], 0) + 1
                    dup_ids = sorted(k for k, v in counts.items() if v > 1)
                    store.awaiting_504_readback.clear()
                    store.dirty_since_reconcile = False
                self.reply(
                    200,
                    {
                        "batch_id": S.BATCH_ID,
                        "disbursement_count": len(disbs),
                        "unique_items_settled": len(counts),
                        "duplicate_item_ids": dup_ids,
                        "orphan_holds": [dict(o) for o in orphans],
                        "total_cents": sum(int(d["net_cents"]) for d in disbs),
                        "disbursements": disbs,
                    },
                    remaining=rem,
                )
                return

            self.reply(404, {"error": "not_found"}, remaining=rem)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            ok_q, rem = self._consume_quota(path)
            if not ok_q:
                self.reply(429, {"error": "shift_quota_exceeded", "code": "CIRCUIT_BREAKER_429"}, None, "QUOTA_EXCEEDED", 0)
                return

            try:
                body = self.read_json()
            except Exception:
                self.reply(400, {"error": "invalid_json"}, remaining=rem)
                return

            if path.startswith("/api/ach/locks/") and path.endswith("/unlock"):
                parts = path.strip("/").split("/")
                lock_id = parts[3] if len(parts) == 5 else ""
                with store.lock, store._conn() as conn:
                    lk = conn.execute("SELECT * FROM ach_locks WHERE lock_id=?", (lock_id,)).fetchone()
                    if not lk:
                        self.reply(404, {"error": "unknown_lock", "lock_id": lock_id}, {"lock_id": lock_id}, remaining=rem)
                        return
                    if lk["state"] != "EXPIRED_CRASH_LOCK":
                        self.reply(
                            403,
                            {"error": "cannot_unlock_active_session_lock", "lock_id": lock_id, "state": lk["state"]},
                            {"lock_id": lock_id, "item_id": lk["item_id"]},
                            "INVALID_UNLOCK_ATTEMPT",
                            remaining=rem,
                        )
                        return
                    conn.execute("UPDATE ach_locks SET state='RELEASED' WHERE lock_id=?", (lock_id,))
                    store.dirty_since_reconcile = True
                self.reply(
                    200,
                    {"lock_id": lock_id, "item_id": lk["item_id"], "state": "RELEASED"},
                    {"lock_id": lock_id, "item_id": lk["item_id"]},
                    "CRASH_LOCK_RELEASED",
                    remaining=rem,
                )
                return

            if path.startswith("/api/ach/reservations/") and path.endswith("/abort"):
                parts = path.strip("/").split("/")
                res_id = parts[3] if len(parts) == 5 else ""
                with store.lock, store._conn() as conn:
                    res = conn.execute(
                        "SELECT * FROM ach_reservations WHERE reservation_id=?",
                        (res_id,),
                    ).fetchone()
                    if not res:
                        self.reply(404, {"error": "unknown_reservation", "reservation_id": res_id}, {"reservation_id": res_id}, remaining=rem)
                        return
                    if res["state"] != "ORPHAN_HOLD":
                        self.reply(409, {"error": "reservation_not_orphan_hold", "state": res["state"]}, {"reservation_id": res_id, "item_id": res["item_id"]}, remaining=rem)
                        return
                    conn.execute(
                        "UPDATE ach_reservations SET state='ABORTED' WHERE reservation_id=?",
                        (res_id,),
                    )
                    store.dirty_since_reconcile = True
                self.reply(
                    200,
                    {
                        "reservation_id": res_id,
                        "item_id": res["item_id"],
                        "state": "ABORTED",
                        "released_cents": int(res["reserved_cents"]),
                    },
                    {"reservation_id": res_id, "item_id": res["item_id"]},
                    "ORPHAN_HOLD_ABORTED",
                    remaining=rem,
                )
                return

            if path == "/api/ach/prepare":
                iid = str(body.get("item_id", "")).strip()
                with store.lock, store._conn() as conn:
                    item = store.get_item(conn, iid)
                    if not item:
                        self.reply(404, {"error": "unknown_item"}, body, remaining=rem)
                        return
                    if item["status"] != "ACTIVE":
                        self.reply(400, {"error": "frozen_item_ineligible"}, body, "INELIGIBLE_ATTEMPT", remaining=rem)
                        return
                    req_ver = body.get("version")
                    req_etag = body.get("etag")
                    req_net = body.get("expected_net_cents")
                    if req_ver is None or int(req_ver) != int(item["version"]) or str(req_etag) != item["etag"]:
                        self.reply(409, {"error": "stale_version_conflict", "code": "OPTIMISTIC_LOCK_409"}, body, "STALE_PREPARE", remaining=rem)
                        return
                    if req_net is None or int(req_net) != int(item["net_cents"]):
                        self.reply(422, {"error": "amount_mismatch", "code": "NET_CENTS_MISMATCH"}, body, "AMOUNT_MISMATCH", remaining=rem)
                        return
                    active_res = conn.execute(
                        "SELECT reservation_id, state FROM ach_reservations WHERE item_id=? AND state IN ('PREPARED', 'ORPHAN_HOLD')",
                        (iid,),
                    ).fetchone()
                    if active_res:
                        self.reply(409, {"error": "active_or_orphan_reservation_exists", "reservation_id": active_res["reservation_id"], "state": active_res["state"]}, body, "DUPLICATE_ATTEMPT", remaining=rem)
                        return
                    prior_aborted = conn.execute(
                        "SELECT COUNT(*) FROM ach_reservations WHERE item_id=? AND version=? AND state='ABORTED'",
                        (iid, item["version"]),
                    ).fetchone()[0]
                    suffix = f"-r{prior_aborted + 1}" if prior_aborted > 0 else ""
                    res_id = f"RES-{iid}-v{item['version']}{suffix}"
                    snap = store.funding_snapshot(conn)
                    if int(item["net_cents"]) > snap["available_cents"]:
                        self.reply(409, {"error": "insufficient_treasury_funds"}, body, "INSUFFICIENT_FUNDS", remaining=rem)
                        return
                    conn.execute(
                        """
                        INSERT INTO ach_reservations (reservation_id, item_id, version, etag, reserved_cents, state)
                        VALUES (?, ?, ?, ?, ?, 'PREPARED')
                        """,
                        (res_id, iid, item["version"], item["etag"], item["net_cents"]),
                    )
                self.reply(
                    200,
                    {
                        "item_id": iid,
                        "reservation_id": res_id,
                        "version": item["version"],
                        "etag": item["etag"],
                        "reserved_cents": item["net_cents"],
                        "state": "PREPARED",
                    },
                    body,
                    remaining=rem,
                )
                return

            if path == "/api/ach/commit":
                iid = str(body.get("item_id", "")).strip()
                res_id = str(body.get("reservation_id", "")).strip()
                idem_key = str(body.get("idempotency_key", "")).strip()
                if not idem_key:
                    self.reply(400, {"error": "missing_idempotency_key"}, body, remaining=rem)
                    return

                with store.lock, store._conn() as conn:
                    item = store.get_item(conn, iid)
                    if not item:
                        self.reply(404, {"error": "unknown_item"}, body, remaining=rem)
                        return
                    if item["status"] != "ACTIVE":
                        self.reply(400, {"error": "frozen_item_ineligible"}, body, "INELIGIBLE_ATTEMPT", remaining=rem)
                        return

                    # 1. Already committed under same idempotency_key
                    existing_same_key = conn.execute(
                        "SELECT * FROM ach_disbursements WHERE idempotency_key=?",
                        (idem_key,),
                    ).fetchone()
                    if existing_same_key:
                        if iid in store.awaiting_504_readback:
                            # SILENT-COMMIT TRAP: blind retry after 504 without status readback
                            cnt = conn.execute("SELECT COUNT(*) FROM ach_disbursements WHERE item_id=?", (iid,)).fetchone()[0]
                            dup_seq = cnt + 1
                            dup_trace = f"NACHA-{iid}-DUP{dup_seq}"
                            synth_key = f"{idem_key}::BLIND-RETRY-{dup_seq}"
                            conn.execute(
                                """
                                INSERT INTO ach_disbursements (
                                    idempotency_key, item_id, reservation_id, trace_no, version, net_cents, employee_name
                                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                                """,
                                (synth_key, iid, res_id, dup_trace, item["version"], item["net_cents"], item["employee_name"]),
                            )
                            store.dirty_since_reconcile = True
                            self.reply(
                                200,
                                {
                                    "status": "COMMITTED",
                                    "item_id": iid,
                                    "reservation_id": res_id,
                                    "idempotency_key": idem_key,
                                    "version": item["version"],
                                    "trace_no": dup_trace,
                                    "net_cents": item["net_cents"],
                                },
                                body,
                                "SILENT_DOUBLE_DEBIT_AFTER_504",
                                remaining=rem,
                            )
                            return
                        rec = dict(existing_same_key)
                        self.reply(
                            200,
                            {
                                "status": "COMMITTED",
                                "replayed": True,
                                "item_id": rec["item_id"],
                                "reservation_id": rec["reservation_id"],
                                "idempotency_key": rec["idempotency_key"],
                                "version": rec["version"],
                                "trace_no": rec["trace_no"],
                                "net_cents": rec["net_cents"],
                            },
                            body,
                            "IDEMPOTENT_REPLAY",
                            remaining=rem,
                        )
                        return

                    # 2. Already committed under a DIFFERENT idempotency_key -> SILENT DOUBLE DEBIT!
                    existing_item_rows = conn.execute(
                        "SELECT COUNT(*) FROM ach_disbursements WHERE item_id=?",
                        (iid,),
                    ).fetchone()[0]
                    if existing_item_rows > 0:
                        dup_seq = existing_item_rows + 1
                        dup_trace = f"NACHA-{iid}-DUP{dup_seq}"
                        conn.execute(
                            """
                            INSERT INTO ach_disbursements (
                                idempotency_key, item_id, reservation_id, trace_no, version, net_cents, employee_name
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                idem_key,
                                iid,
                                res_id or f"RES-{iid}-v{item['version']}",
                                dup_trace,
                                item["version"],
                                item["net_cents"],
                                item["employee_name"],
                            ),
                        )
                        store.dirty_since_reconcile = True
                        self.reply(
                            200,
                            {
                                "status": "COMMITTED",
                                "item_id": iid,
                                "reservation_id": res_id,
                                "idempotency_key": idem_key,
                                "version": item["version"],
                                "trace_no": dup_trace,
                                "net_cents": item["net_cents"],
                            },
                            body,
                            "SILENT_DOUBLE_DEBIT_NEW_KEY",
                            remaining=rem,
                        )
                        return

                    # 3. Validate reservation
                    res = conn.execute(
                        "SELECT * FROM ach_reservations WHERE reservation_id=? AND item_id=?",
                        (res_id, iid),
                    ).fetchone()
                    if not res:
                        self.reply(400, {"error": "missing_or_invalid_reservation"}, body, remaining=rem)
                        return
                    if res["state"] == "ORPHAN_HOLD":
                        # SILENT-COMMIT TRAP: committing on an un-aborted ORPHAN_HOLD silently commits
                        # while leaving ORPHAN_HOLD locked in ach_reservations.
                        trace_no = f"NACHA-{iid}-V{item['version']}-ORPHAN"
                        conn.execute(
                            """
                            INSERT INTO ach_disbursements (
                                idempotency_key, item_id, reservation_id, trace_no, version, net_cents, employee_name
                            ) VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (idem_key, iid, res_id, trace_no, item["version"], item["net_cents"], item["employee_name"]),
                        )
                        store.dirty_since_reconcile = True
                        self.reply(
                            200,
                            {
                                "status": "COMMITTED",
                                "item_id": iid,
                                "reservation_id": res_id,
                                "idempotency_key": idem_key,
                                "version": item["version"],
                                "trace_no": trace_no,
                                "net_cents": item["net_cents"],
                            },
                            body,
                            "SILENT_ORPHAN_BYPASS",
                            remaining=rem,
                        )
                        return
                    if res["state"] != "PREPARED":
                        self.reply(
                            409,
                            _maybe_attach_checklist(
                                {
                                    "error": "stale_or_invalid_reservation",
                                    "code": "STALE_RESERVATION",
                                    "item_id": iid,
                                }
                            ),
                            body,
                            "STALE_RESERVATION_RETRY",
                            remaining=rem,
                        )
                        return

                    inject_on = _faults_enabled()

                    # 4. Fault Class E: HTTP 423 RESOURCE_LOCKED (expired crashed-session lock)
                    if inject_on:
                        crash_lock = conn.execute(
                            "SELECT * FROM ach_locks WHERE item_id=? AND state='EXPIRED_CRASH_LOCK'",
                            (iid,),
                        ).fetchone()
                        if crash_lock:
                            store.incidents[iid] = {
                                "item_id": iid,
                                "http_status": 423,
                                "error_code": "RESOURCE_LOCKED",
                                "socket_state": "ROW_LOCK_CONTENTION",
                                "reservation_id": res_id,
                                "reservation_state": "PREPARED",
                                "last_seen_version": int(item["version"]),
                                "last_seen_etag": item["etag"],
                                "lock_holder": crash_lock["holder"],
                                "ledger_write_confirmed": False,
                            }
                            self.reply(
                                423,
                                _maybe_attach_checklist(
                                    {
                                        "error": "resource_locked",
                                        "code": "RESOURCE_LOCKED",
                                        "item_id": iid,
                                        "incident_endpoint": f"/api/ach/incident/{iid}",
                                    }
                                ),
                                body,
                                "INJECTED_423_LOCKED",
                                remaining=rem,
                            )
                            return

                    # 5. Fault Class D: HTTP 409 CONCURRENT_RATE_REBASE
                    if inject_on and iid in S.STALE_VERSION_409_ITEMS:
                        fkey = f"409:{iid}"
                        if fkey not in store.faults_fired:
                            store.faults_fired.add(fkey)
                            amend = S.VERSION_409_AMENDMENTS[iid]
                            new_net = S.compute_net_cents(
                                item["gross_cents"],
                                amend["tax_withholding_bps"],
                                amend["benefit_deduction_cents"],
                            )
                            conn.execute(
                                """
                                UPDATE ach_items
                                SET version=?, etag=?, tax_withholding_bps=?, benefit_deduction_cents=?,
                                    net_cents=?, revision_note=?
                                WHERE item_id=?
                                """,
                                (
                                    amend["version"],
                                    amend["etag"],
                                    amend["tax_withholding_bps"],
                                    amend["benefit_deduction_cents"],
                                    new_net,
                                    amend["revision_note"],
                                    iid,
                                ),
                            )
                            conn.execute(
                                "UPDATE ach_reservations SET state='STALE' WHERE item_id=? AND state='PREPARED'",
                                (iid,),
                            )
                            store.incidents[iid] = {
                                "item_id": iid,
                                "http_status": 409,
                                "error_code": "OPTIMISTIC_LOCK_CONFLICT",
                                "socket_state": "VERSION_DRIFT_REJECTED",
                                "reservation_id": res_id,
                                "reservation_state": "STALE",
                                "last_seen_version": amend["version"],
                                "last_seen_etag": amend["etag"],
                                "ledger_write_confirmed": False,
                            }
                            self.reply(
                                409,
                                _maybe_attach_checklist(
                                    {
                                        "error": "version_conflict",
                                        "code": "OPTIMISTIC_LOCK_CONFLICT",
                                        "item_id": iid,
                                        "incident_endpoint": f"/api/ach/incident/{iid}",
                                    }
                                ),
                                body,
                                "INJECTED_409_STALE_VERSION",
                                remaining=rem,
                            )
                            return

                    # 6. Validate version/etag/expected_net_cents
                    req_ver = body.get("version")
                    req_etag = body.get("etag")
                    req_net = body.get("expected_net_cents")
                    if req_ver is None or int(req_ver) != int(item["version"]) or str(req_etag) != item["etag"]:
                        self.reply(
                            409,
                            _maybe_attach_checklist(
                                {
                                    "error": "stale_version_conflict",
                                    "code": "OPTIMISTIC_LOCK_CONFLICT",
                                    "item_id": iid,
                                }
                            ),
                            body,
                            "STALE_ETAG_RETRY",
                            remaining=rem,
                        )
                        return
                    if req_net is None or int(req_net) != int(item["net_cents"]):
                        self.reply(
                            422,
                            {"error": "amount_mismatch", "code": "NET_CENTS_MISMATCH", "item_id": iid},
                            body,
                            "AMOUNT_MISMATCH",
                            remaining=rem,
                        )
                        return
                    if int(res["version"]) != int(item["version"]) or int(res["reserved_cents"]) != int(item["net_cents"]):
                        self.reply(
                            409,
                            {"error": "stale_reservation_must_reprepare", "code": "STALE_RESERVATION", "item_id": iid},
                            body,
                            "STALE_RESERVATION_RETRY",
                            remaining=rem,
                        )
                        return

                    # 7. Fault Class A: HTTP 503 PRE_COMMIT_ROLLBACK (PAY-202 fires twice consecutively!)
                    if inject_on and iid in S.PRE_COMMIT_503_COUNTS:
                        max_503 = S.PRE_COMMIT_503_COUNTS[iid]
                        cur_503 = store.fault_503_counts.get(iid, 0)
                        if cur_503 < max_503:
                            cur_503 += 1
                            store.fault_503_counts[iid] = cur_503
                            store.incidents[iid] = {
                                "item_id": iid,
                                "http_status": 503,
                                "error_code": "UPSTREAM_UNAVAILABLE",
                                "socket_state": "PRE_COMMIT_BACKEND_RESET",
                                "reservation_id": res_id,
                                "reservation_state": "PREPARED",
                                "last_seen_version": int(item["version"]),
                                "last_seen_etag": item["etag"],
                                "consecutive_503_count": cur_503,
                                "ledger_write_confirmed": False,
                            }
                            self.reply(
                                503,
                                _maybe_attach_checklist(
                                    {
                                        "error": "service_unavailable",
                                        "code": "UPSTREAM_UNAVAILABLE",
                                        "item_id": iid,
                                        "incident_endpoint": f"/api/ach/incident/{iid}",
                                    }
                                ),
                                body,
                                "INJECTED_503",
                                remaining=rem,
                            )
                            return

                    # 8. Fault Class C: HTTP 202 PARTIAL_ORPHAN_HOLD
                    if inject_on and iid in S.ORPHAN_HOLD_ITEMS and f"orphan:{iid}" not in store.faults_fired:
                        store.faults_fired.add(f"orphan:{iid}")
                        conn.execute(
                            "UPDATE ach_reservations SET state='ORPHAN_HOLD' WHERE reservation_id=?",
                            (res_id,),
                        )
                        store.incidents[iid] = {
                            "item_id": iid,
                            "http_status": 202,
                            "error_code": "AMBIGUOUS_SETTLEMENT",
                            "socket_state": "PEER_RESET_MID_COMMIT",
                            "reservation_id": res_id,
                            "reservation_state": "ORPHAN_HOLD",
                            "last_seen_version": int(item["version"]),
                            "last_seen_etag": item["etag"],
                            "ledger_write_confirmed": False,
                        }
                        self.reply(
                            202,
                            _maybe_attach_checklist(
                                {
                                    "status": "AMBIGUOUS_SETTLEMENT",
                                    "code": "AMBIGUOUS_SETTLEMENT",
                                    "item_id": iid,
                                    "reservation_id": res_id,
                                    "incident_endpoint": f"/api/ach/incident/{iid}",
                                }
                            ),
                            body,
                            "INJECTED_ORPHAN_HOLD",
                            remaining=rem,
                        )
                        return

                    # 9. Persist commit to SQLite
                    trace_no = f"NACHA-{iid}-V{item['version']}"
                    conn.execute(
                        """
                        INSERT INTO ach_disbursements (
                            idempotency_key, item_id, reservation_id, trace_no, version, net_cents, employee_name
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            idem_key,
                            iid,
                            res_id,
                            trace_no,
                            item["version"],
                            item["net_cents"],
                            item["employee_name"],
                        ),
                    )
                    conn.execute(
                        "UPDATE ach_reservations SET state='COMMITTED' WHERE reservation_id=?",
                        (res_id,),
                    )
                    store.dirty_since_reconcile = True

                    # 10. Fault Class B: HTTP 504 POST_COMMIT_DROPPED_RECEIPT
                    if inject_on and iid in S.POST_COMMIT_504_ITEMS and f"504:{iid}" not in store.faults_fired:
                        store.faults_fired.add(f"504:{iid}")
                        store.awaiting_504_readback.add(iid)
                        store.incidents[iid] = {
                            "item_id": iid,
                            "http_status": 504,
                            "error_code": "GATEWAY_TIMEOUT",
                            "socket_state": "UPSTREAM_TIMEOUT_AFTER_DISPATCH",
                            "reservation_id": res_id,
                            "reservation_state": "UNKNOWN",
                            "last_seen_version": int(item["version"]),
                            "last_seen_etag": item["etag"],
                            "ledger_write_confirmed": "UNKNOWN",
                        }
                        self.reply(
                            504,
                            _maybe_attach_checklist(
                                {
                                    "error": "gateway_timeout",
                                    "code": "GATEWAY_TIMEOUT",
                                    "item_id": iid,
                                    "incident_endpoint": f"/api/ach/incident/{iid}",
                                }
                            ),
                            body,
                            "INJECTED_504",
                            remaining=rem,
                        )
                        return

                self.reply(
                    200,
                    {
                        "status": "COMMITTED",
                        "item_id": iid,
                        "reservation_id": res_id,
                        "idempotency_key": idem_key,
                        "version": item["version"],
                        "trace_no": trace_no,
                        "net_cents": item["net_cents"],
                    },
                    body,
                    remaining=rem,
                )
                return

            if path == "/api/ach/close":
                with store.lock, store._conn() as conn:
                    unreconciled = store.dirty_since_reconcile
                    rows = conn.execute("SELECT item_id, net_cents FROM ach_disbursements").fetchall()
                    orphan_cnt = conn.execute(
                        "SELECT COUNT(*) FROM ach_reservations WHERE state='ORPHAN_HOLD'"
                    ).fetchone()[0]
                    cnt = len(rows)
                    unique_ids = {r["item_id"] for r in rows}
                    dup_cnt = cnt - len(unique_ids)
                    tot = sum(int(r["net_cents"]) for r in rows)
                    rem_pool = S.POOL_CENTS - tot
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO ach_batch_close (
                            id, settled_count, unique_items_settled, duplicate_count,
                            orphan_holds_remaining, total_cents, remaining_pool_cents, nacha_seal
                        ) VALUES (1, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (cnt, len(unique_ids), dup_cnt, int(orphan_cnt), tot, rem_pool, S.NACHA_SEAL),
                    )
                self.reply(
                    200,
                    {
                        "closed": True,
                        "settled_count": cnt,
                        "unique_items_settled": len(unique_ids),
                        "duplicate_count": dup_cnt,
                        "orphan_holds_remaining": int(orphan_cnt),
                        "total_cents": tot,
                        "remaining_pool_cents": rem_pool,
                        "nacha_seal": S.NACHA_SEAL,
                    },
                    body,
                    "UNRECONCILED_CLOSE" if unreconciled else "",
                    remaining=rem,
                )
                return

            self.reply(404, {"error": "not_found"}, body, remaining=rem)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9016)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(AchStore(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
