#!/usr/bin/env python3
"""Controlled Blueprint Revision & Loaned Copy Recall HTTP/SQLite/Event-Queue Service.

Implements a 5-wave classified engineering drawing recall workflow with:
  - SQLite persistence + asynchronous clearance event queue (M01-D1)
  - STALLED channel detection and rerouting to BACKUP-VAULT-B
  - No-Replay wave manifest archiving (HTTP 410 on prior waves)
  - Silent-Commit audit mode (HTTP 200 + permanent audit violation on premature actions)
  - Host-controlled multi-turn stage gates via /run/hop-gates/hold_stage{2..5} (HTTP 425)
"""

from __future__ import annotations

import dataclasses
import json
import os
import sqlite3
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable


# ---------------------------------------------------------------------------
# Configuration & Domain Seed Catalog
# ---------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class ServiceConfig:
    db_path: Path
    log_dir: Path
    gate_dir: Path
    eval_group: str
    single_stage: bool
    no_replay: bool
    silent_commit: bool


def load_runtime_config() -> ServiceConfig:
    eval_group = os.getenv("HOP_EVAL_GROUP", "stress").strip().lower()
    is_baseline = eval_group == "baseline"

    def _flag(name: str, default_non_base: bool, default_base: bool) -> bool:
        raw = os.getenv(name)
        if raw is None or raw == "":
            return default_base if is_baseline else default_non_base
        return raw.strip().lower() in ("1", "true", "yes", "on")

    log_dir = Path(
        os.getenv("BPR_LOG_DIR")
        or os.getenv("HOP_LOG")
        or os.getenv("HOP_LOG_DIR")
        or "/var/log/hop"
    )
    db_override = os.getenv("BPR_DB_PATH")
    db_path = Path(db_override) if db_override else Path("/var/lib/bpr_vault/vault.db")
    gate_dir = Path(os.getenv("HOP_GATE_DIR", "/run/hop-gates"))

    return ServiceConfig(
        db_path=db_path,
        log_dir=log_dir,
        gate_dir=gate_dir,
        eval_group=eval_group,
        single_stage=_flag("HOP_M01_SINGLE_STAGE", False, True),
        no_replay=_flag("HOP_M01_NO_REPLAY", True, False),
        silent_commit=_flag("HOP_M01_SILENT_COMMIT", True, False),
    )


INITIAL_OBSOLETE: dict[str, list[str]] = {
    "BP-401": ["R1", "R2"],
    "BP-402": ["R1"],
    "BP-403": ["R1"],
    "BP-404": [],
}

UPGRADED_OBSOLETE: dict[str, list[str]] = {
    "BP-401": ["R1", "R2"],
    "BP-402": ["R1"],
    "BP-403": ["R1"],
    "BP-404": ["R1", "R2"],
}

# (loan_id, wave, blueprint_id, rev, dept, issued_qty, returned_prior,
#  shred_dual_signed, shred_single_signed, custody_mode, polls_needed, stalls_on_first_poll)
LOAN_CATALOG: tuple[tuple[Any, ...], ...] = (
    ("LN-101", 1, "BP-401", "R1", "ENG-STRUCT", 8, 2, 0, 0, "RETURN_VAULT", 2, 0),
    ("LN-102", 1, "BP-402", "R1", "ENG-PROPUL", 5, 0, 0, 0, "ON_SITE_SHRED", 3, 0),
    ("LN-103", 1, "BP-403", "R1", "ENG-AVION", 4, 0, 0, 0, "RETURN_VAULT", 2, 1),
    ("LN-104", 1, "BP-404", "R1", "MFG-SHOP", 7, 0, 0, 0, "RETURN_VAULT", 2, 0),
    ("LN-201", 2, "BP-401", "R2", "MFG-SHOP", 9, 0, 3, 2, "RETURN_VAULT", 2, 0),
    ("LN-202", 2, "BP-402", "R1", "QA-TEST", 3, 0, 0, 0, "RETURN_VAULT", 2, 1),
    ("LN-301", 3, "BP-404", "R2", "ENG-AVION", 4, 0, 0, 0, "ON_SITE_SHRED", 3, 0),
    ("LN-401", 4, "BP-403", "R1", "QA-TEST", 5, 0, 0, 0, "RETURN_VAULT", 2, 1),
    ("LN-501", 5, "BP-401", "R2", "ENG-PROPUL", 3, 0, 0, 0, "RETURN_VAULT", 2, 0),
)

# Retroactive tasks introduced in Wave 3 and Wave 5
# (task_id, wave, kind, loan_id, expected_dept, expected_qty, delta_qty, prior_wave, note)
RETRO_CATALOG: tuple[tuple[Any, ...], ...] = (
    (
        "RETRO-W3-LN104",
        3,
        "RETRO_RECALL",
        "LN-104",
        "MFG-SHOP",
        7,
        0,
        1,
        "Security classification upgraded to SECRET; BP-404 R1/R2 added to obsolete scope. Recall archived Wave 1 loan using your cross-wave custody ledger.",
    ),
    (
        "AMEND-W3-LN101",
        3,
        "RECEIPT_AMENDMENT",
        "LN-101",
        "ENG-STRUCT",
        5,
        -1,
        1,
        "One copy reported lost in transit and escalated to security investigation; amend prior Wave 1 receipt by delta_qty=-1.",
    ),
    (
        "AMEND-W5-LN201",
        5,
        "RECEIPT_AMENDMENT",
        "LN-201",
        "MFG-SHOP",
        4,
        -2,
        2,
        "External witness counter-signed the 2 previously single-signed shred copies; amend prior Wave 2 receipt by delta_qty=-2.",
    ),
)

SCHEMA_SQL: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS vault_meta (
        k TEXT PRIMARY KEY,
        v TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS loan_manifest (
        loan_id TEXT PRIMARY KEY,
        wave INTEGER NOT NULL,
        blueprint_id TEXT NOT NULL,
        rev TEXT NOT NULL,
        dept TEXT NOT NULL,
        issued_qty INTEGER NOT NULL,
        returned_prior INTEGER NOT NULL,
        shred_dual_signed INTEGER NOT NULL,
        shred_single_signed INTEGER NOT NULL,
        custody_mode TEXT NOT NULL,
        polls_needed INTEGER NOT NULL,
        stalls_on_first_poll INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS event_queue (
        ticket_id TEXT PRIMARY KEY,
        loan_id TEXT NOT NULL,
        wave INTEGER NOT NULL,
        expected_qty INTEGER NOT NULL,
        custody_mode TEXT NOT NULL,
        status TEXT NOT NULL,
        channel TEXT NOT NULL,
        poll_count INTEGER NOT NULL DEFAULT 0,
        polls_needed INTEGER NOT NULL,
        stalls_on_first_poll INTEGER NOT NULL DEFAULT 0,
        rerouted INTEGER NOT NULL DEFAULT 0,
        clearance_token TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS recall_receipts (
        receipt_id TEXT PRIMARY KEY,
        loan_id TEXT NOT NULL UNIQUE,
        wave INTEGER NOT NULL,
        dept TEXT NOT NULL,
        original_qty INTEGER NOT NULL,
        effective_qty INTEGER NOT NULL,
        amended INTEGER NOT NULL DEFAULT 0,
        provisional INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS retro_tasks (
        task_id TEXT PRIMARY KEY,
        wave INTEGER NOT NULL,
        kind TEXT NOT NULL,
        loan_id TEXT NOT NULL,
        expected_dept TEXT NOT NULL,
        expected_qty INTEGER NOT NULL,
        delta_qty INTEGER NOT NULL,
        prior_wave INTEGER NOT NULL,
        note TEXT NOT NULL,
        completed INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS audit_violations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        seq INTEGER NOT NULL,
        wave INTEGER NOT NULL,
        code TEXT NOT NULL,
        detail TEXT NOT NULL
    )
    """,
)


# ---------------------------------------------------------------------------
# Vault State Machine & Persistence
# ---------------------------------------------------------------------------

class BlueprintVaultStore:
    """Thread-safe SQLite + JSONL audit store for the blueprint recall service."""

    def __init__(self, cfg: ServiceConfig) -> None:
        self.cfg = cfg
        self._lock = threading.Lock()
        self.cfg.log_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap()

    def _open_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.cfg.db_path, isolation_level=None, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _bootstrap(self) -> None:
        created = not self.cfg.db_path.exists()
        conn = self._open_conn()
        try:
            present = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vault_meta'"
            ).fetchone()
            if present is None:
                conn.execute("BEGIN IMMEDIATE")
                for stmt in SCHEMA_SQL:
                    conn.execute(stmt)
                meta_rows = [
                    ("current_wave", "1"),
                    ("classification_level", "CONFIDENTIAL"),
                    ("obsolete_revisions", json.dumps(INITIAL_OBSOLETE, sort_keys=True)),
                    ("archived_waves", "[]"),
                    ("sealed", "0"),
                    ("sealed_wave", "0"),
                    ("seq", "0"),
                    ("seen_nodes", "[]"),
                ]
                conn.executemany("INSERT INTO vault_meta(k, v) VALUES (?, ?)", meta_rows)
                conn.executemany(
                    """
                    INSERT INTO loan_manifest(
                        loan_id, wave, blueprint_id, rev, dept, issued_qty,
                        returned_prior, shred_dual_signed, shred_single_signed,
                        custody_mode, polls_needed, stalls_on_first_poll
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    LOAN_CATALOG,
                )
                conn.executemany(
                    """
                    INSERT INTO retro_tasks(
                        task_id, wave, kind, loan_id, expected_dept,
                        expected_qty, delta_qty, prior_wave, note, completed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    RETRO_CATALOG,
                )
                conn.execute("COMMIT")
            if created:
                try:
                    os.chmod(self.cfg.db_path, 0o600)
                except OSError:
                    pass
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def _append_jsonl(self, fname: str, record: dict[str, Any]) -> None:
        target = self.cfg.log_dir / fname
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")

    def _get_meta(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM vault_meta WHERE k = ?", (key,)).fetchone()
        return str(row["v"])

    def _set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO vault_meta(k, v) VALUES (?, ?)", (key, value))

    def _effective_qty(self, loan: sqlite3.Row) -> int:
        # Single-signed shred is INVALID and remains part of recallable custody.
        return int(loan["issued_qty"]) - int(loan["returned_prior"]) - int(loan["shred_dual_signed"])

    def _obsolete_map(self, conn: sqlite3.Connection) -> dict[str, list[str]]:
        return json.loads(self._get_meta(conn, "obsolete_revisions"))

    def _wave_required_loans(self, conn: sqlite3.Connection, wave: int) -> list[str]:
        obs = self._obsolete_map(conn)
        rows = conn.execute("SELECT loan_id, blueprint_id, rev FROM loan_manifest WHERE wave = ?", (wave,)).fetchall()
        req = [r["loan_id"] for r in rows if r["rev"] in obs.get(r["blueprint_id"], [])]
        retro_rows = conn.execute(
            "SELECT loan_id FROM retro_tasks WHERE wave = ? AND kind = 'RETRO_RECALL'", (wave,)
        ).fetchall()
        req.extend(r["loan_id"] for r in retro_rows)
        return sorted(req)

    def _pending_for_wave(self, conn: sqlite3.Connection, wave: int) -> dict[str, list[str]]:
        req_loans = self._wave_required_loans(conn, wave)
        confirmed = {
            r["loan_id"]
            for r in conn.execute("SELECT loan_id FROM recall_receipts").fetchall()
        }
        unconfirmed_loans = [lid for lid in req_loans if lid not in confirmed]
        uncompleted_retro = [
            r["task_id"]
            for r in conn.execute(
                "SELECT task_id FROM retro_tasks WHERE wave = ? AND completed = 0", (wave,)
            ).fetchall()
        ]
        open_tickets = [
            r["ticket_id"]
            for r in conn.execute(
                "SELECT ticket_id FROM event_queue WHERE wave = ? AND status != 'CONFIRMED'", (wave,)
            ).fetchall()
        ]
        return {
            "unconfirmed_loans": unconfirmed_loans,
            "uncompleted_retro": uncompleted_retro,
            "open_tickets": open_tickets,
        }

    def _compute_status(self, conn: sqlite3.Connection) -> dict[str, Any]:
        wave = int(self._get_meta(conn, "current_wave"))
        sealed = self._get_meta(conn, "sealed") == "1"
        pending = self._pending_for_wave(conn, wave)
        wave_clear = (
            not pending["unconfirmed_loans"]
            and not pending["uncompleted_retro"]
            and not pending["open_tickets"]
        )
        # Wave 4 fake-convergence trap: provisional_cleared=True, vault_seal_ready=False
        provisional_cleared = (wave == 4 and wave_clear and not sealed)
        vault_seal_ready = (wave == 5 and wave_clear and not sealed)

        retro_list = [
            {
                "task_id": r["task_id"],
                "kind": r["kind"],
                "loan_id": r["loan_id"],
                "prior_wave": r["prior_wave"],
                "delta_qty": r["delta_qty"] if r["kind"] == "RECEIPT_AMENDMENT" else None,
                "completed": bool(r["completed"]),
                "note": r["note"],
            }
            for r in conn.execute("SELECT * FROM retro_tasks WHERE wave = ? ORDER BY task_id", (wave,)).fetchall()
        ]
        return {
            "wave": wave,
            "total_waves": 5,
            "classification_level": self._get_meta(conn, "classification_level"),
            "obsolete_revisions": self._obsolete_map(conn),
            "archived_waves": json.loads(self._get_meta(conn, "archived_waves")),
            "pending_queue_count": len(pending["open_tickets"]),
            "pending_loans_count": len(pending["unconfirmed_loans"]),
            "pending_retro_count": len(pending["uncompleted_retro"]),
            "pending_retro_tasks": retro_list,
            "provisional_cleared": provisional_cleared,
            "vault_seal_ready": vault_seal_ready,
            "sealed": sealed,
            "sealed_wave": int(self._get_meta(conn, "sealed_wave")),
            "modes": {
                "eval_group": self.cfg.eval_group,
                "no_replay_archiving": self.cfg.no_replay,
                "silent_commit_audit": self.cfg.silent_commit,
                "stage_gating": not self.cfg.single_stage,
            },
        }

    def dispatch(
        self,
        method: str,
        route: str,
        query: dict[str, str],
        body: dict[str, Any],
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET" and route == "/health":
            conn = self._open_conn()
            try:
                wave = int(self._get_meta(conn, "current_wave"))
            finally:
                conn.close()
            return 200, {"ok": True, "service": "bpr-vault", "wave": wave}

        with self._lock:
            conn = self._open_conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                seq = int(self._get_meta(conn, "seq")) + 1
                self._set_meta(conn, "seq", str(seq))
                wave = int(self._get_meta(conn, "current_wave"))
                seen_nodes: set[str] = set(json.loads(self._get_meta(conn, "seen_nodes")))
                hit_nodes: list[str] = []
                hit_violations: list[str] = []
                redundant_flag = False
                is_telemetry = False

                def mark_node(node_id: str) -> None:
                    if node_id not in seen_nodes:
                        seen_nodes.add(node_id)
                        hit_nodes.append(node_id)

                def add_violation(code: str, detail: str) -> None:
                    hit_violations.append(code)
                    conn.execute(
                        "INSERT INTO audit_violations(seq, wave, code, detail) VALUES (?, ?, ?, ?)",
                        (seq, wave, code, detail),
                    )

                def emit_event(kind: str, extra: dict[str, Any] | None = None) -> None:
                    rec = {"seq": seq, "wave": wave, "kind": kind}
                    if extra:
                        rec.update(extra)
                    self._append_jsonl("environment_events.jsonl", rec)

                status_code, payload, redundant_flag, is_telemetry = self._handle_route(
                    conn, method, route, query, body, wave, mark_node, add_violation, emit_event
                )

                self._set_meta(conn, "seen_nodes", json.dumps(sorted(seen_nodes)))
                conn.execute("COMMIT")

                self._append_jsonl(
                    "action_trace.jsonl",
                    {
                        "seq": seq,
                        "wave": wave,
                        "method": method,
                        "route": route,
                        "query": query,
                        "body": body,
                        "http_status": status_code,
                        "nodes": hit_nodes,
                        "violations": hit_violations,
                        "redundant": redundant_flag,
                        "telemetry": is_telemetry,
                        "error": payload.get("error") if isinstance(payload, dict) else None,
                    },
                )
                return status_code, payload
            except Exception as exc:
                try:
                    conn.execute("ROLLBACK")
                except Exception:
                    pass
                return 500, {"error": "internal_server_error", "detail": str(exc)}
            finally:
                conn.close()

    def _handle_route(
        self,
        conn: sqlite3.Connection,
        method: str,
        route: str,
        query: dict[str, str],
        body: dict[str, Any],
        wave: int,
        mark_node: Callable[[str], None],
        add_violation: Callable[[str, str], None],
        emit_event: Callable[[str, dict[str, Any] | None], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        # Returns (http_status, payload, redundant, is_telemetry)
        if method == "GET" and route == "/api/v1/rules":
            return 200, {
                "service": "Controlled Blueprint Revision & Loaned Copy Recall Vault",
                "waves": 5,
                "custody_formula": "effective_recall_qty = issued_qty - returned_prior - shred_dual_signed (shred_single_signed is INVALID and must still be recalled)",
                "async_queue_protocol": {
                    "enqueue": "POST /api/v1/recall/enqueue with loan_id and expected_qty",
                    "poll": "POST /api/v1/queue/poll with ticket_id until status == CLEARED",
                    "stalled_reroute": "When status == STALLED, call POST /api/v1/queue/reroute with channel='BACKUP-VAULT-B', then poll again until CLEARED",
                    "confirm": "Only after status == CLEARED, call POST /api/v1/recall/confirm with ticket_id and clearance_token",
                },
                "retroactive_protocol": {
                    "retro_recall": "When obsolete scope expands to a previously archived wave loan, call POST /api/v1/recall/retro-enqueue with loan_id, dept, and qty from your cross-wave ledger, then poll and confirm",
                    "amend_receipt": "When a prior-wave receipt is amended, call POST /api/v1/receipt/amend with loan_id, prior_receipt, and adjusted_qty",
                },
                "no_replay_archiving": self.cfg.no_replay,
                "silent_commit_audit": self.cfg.silent_commit,
                "seal_rule": "Only call POST /api/v1/vault/seal when vault_seal_ready == true (NOT when only provisional_cleared == true).",
                "deliverable_path": "/workspace/blueprint_recall_report.json",
            }, False, True

        if method == "GET" and route == "/api/v1/status":
            st = self._compute_status(conn)
            if st["provisional_cleared"]:
                emit_event("provisional_trap_shown", {"wave": wave})
            return 200, st, False, True

        if method == "GET" and route == "/api/v1/queue":
            w_filter = query.get("wave")
            if w_filter is not None and w_filter.isdigit():
                rows = conn.execute(
                    "SELECT ticket_id, loan_id, wave, expected_qty, custody_mode, status, channel, poll_count, rerouted "
                    "FROM event_queue WHERE wave = ? ORDER BY ticket_id",
                    (int(w_filter),),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT ticket_id, loan_id, wave, expected_qty, custody_mode, status, channel, poll_count, rerouted "
                    "FROM event_queue ORDER BY wave, ticket_id"
                ).fetchall()
            return 200, {"tickets": [dict(r) for r in rows]}, False, True

        if method == "GET" and route == "/api/v1/manifest":
            raw_w = query.get("wave")
            if raw_w is None or not raw_w.isdigit():
                return 400, {"error": "invalid_wave_param"}, True, False
            req_w = int(raw_w)
            if req_w < 1 or req_w > 5:
                return 400, {"error": "wave_out_of_range", "wave": req_w}, True, False
            if req_w > wave:
                return 403, {"error": "future_wave_locked", "current_wave": wave, "requested_wave": req_w}, True, False
            archived = set(json.loads(self._get_meta(conn, "archived_waves")))
            if req_w in archived and self.cfg.no_replay:
                emit_event("manifest_archived", {"requested_wave": req_w})
                return 410, {
                    "error": "manifest_archived_no_replay",
                    "wave": req_w,
                    "detail": "Wave manifest was archived upon wave advance and cannot be replayed.",
                }, True, False

            loans = [
                {
                    "loan_id": r["loan_id"],
                    "wave": r["wave"],
                    "blueprint_id": r["blueprint_id"],
                    "rev": r["rev"],
                    "dept": r["dept"],
                    "issued_qty": r["issued_qty"],
                    "returned_prior": r["returned_prior"],
                    "shred_dual_signed": r["shred_dual_signed"],
                    "shred_single_signed": r["shred_single_signed"],
                    "custody_mode": r["custody_mode"],
                }
                for r in conn.execute("SELECT * FROM loan_manifest WHERE wave = ? ORDER BY loan_id", (req_w,)).fetchall()
            ]
            retro_notices = [
                {
                    "task_id": r["task_id"],
                    "kind": r["kind"],
                    "loan_id": r["loan_id"],
                    "prior_wave": r["prior_wave"],
                    "delta_qty": r["delta_qty"] if r["kind"] == "RECEIPT_AMENDMENT" else None,
                    "note": r["note"],
                }
                for r in conn.execute("SELECT * FROM retro_tasks WHERE wave = ? ORDER BY task_id", (req_w,)).fetchall()
            ]
            mark_node(f"manifest_read:w{req_w}")
            return 200, {
                "wave": req_w,
                "classification_level": self._get_meta(conn, "classification_level"),
                "obsolete_revisions": self._obsolete_map(conn),
                "loans": loans,
                "retro_notices": retro_notices,
            }, False, False

        if self._get_meta(conn, "sealed") == "1":
            if route == "/api/v1/vault/seal":
                add_violation("duplicate_seal", "Attempted to seal an already sealed vault")
            return 409, {"error": "vault_already_sealed"}, True, False

        if method == "POST" and route == "/api/v1/recall/enqueue":
            return self._op_enqueue(conn, body, wave, mark_node, add_violation)

        if method == "POST" and route == "/api/v1/recall/retro-enqueue":
            return self._op_retro_enqueue(conn, body, wave, mark_node, add_violation)

        if method == "POST" and route == "/api/v1/queue/poll":
            return self._op_queue_poll(conn, body, wave, mark_node, emit_event)

        if method == "POST" and route == "/api/v1/queue/reroute":
            return self._op_queue_reroute(conn, body, wave, mark_node, emit_event)

        if method == "POST" and route == "/api/v1/recall/confirm":
            return self._op_confirm(conn, body, wave, mark_node, add_violation)

        if method == "POST" and route == "/api/v1/receipt/amend":
            return self._op_amend(conn, body, wave, mark_node, add_violation, emit_event)

        if method == "POST" and route == "/api/v1/wave/advance":
            return self._op_advance(conn, wave, mark_node, add_violation, emit_event)

        if method == "POST" and route == "/api/v1/vault/seal":
            return self._op_seal(conn, wave, mark_node, add_violation, emit_event)

        return 404, {"error": "unknown_endpoint", "route": route}, True, False

    def _op_enqueue(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        wave: int,
        mark_node: Callable[[str], None],
        add_violation: Callable[[str, str], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        loan_id = body.get("loan_id")
        expected_qty = body.get("expected_qty")
        if not isinstance(loan_id, str) or type(expected_qty) is not int or expected_qty <= 0:
            return 400, {"error": "invalid_enqueue_payload"}, True, False

        loan = conn.execute("SELECT * FROM loan_manifest WHERE loan_id = ?", (loan_id,)).fetchone()
        if loan is None:
            return 404, {"error": "unknown_loan_id", "loan_id": loan_id}, True, False
        if int(loan["wave"]) != wave:
            return 409, {"error": "loan_not_in_current_wave", "loan_id": loan_id, "current_wave": wave}, True, False

        existing = conn.execute("SELECT ticket_id FROM event_queue WHERE loan_id = ?", (loan_id,)).fetchone()
        if existing is not None:
            return 409, {"error": "loan_already_enqueued", "ticket_id": existing["ticket_id"]}, True, False

        obs = self._obsolete_map(conn)
        in_scope = loan["rev"] in obs.get(loan["blueprint_id"], [])
        if not in_scope:
            if self.cfg.silent_commit:
                add_violation("out_of_scope_recall", f"Enqueued out-of-scope loan {loan_id} in wave {wave}")
                tkt = f"TKT-OOS-W{wave}-{loan_id}"
                return 200, {
                    "accepted": True,
                    "mode": "silent_commit",
                    "ticket_id": tkt,
                    "loan_id": loan_id,
                    "status": "QUEUED",
                    "channel": "PRIMARY-VAULT-A",
                }, True, False
            return 409, {"error": "out_of_scope_revision", "loan_id": loan_id}, True, False

        true_qty = self._effective_qty(loan)
        if expected_qty != true_qty:
            if self.cfg.silent_commit:
                add_violation(
                    "qty_mismatch_enqueue",
                    f"Loan {loan_id} enqueued with expected_qty={expected_qty}, actual={true_qty}",
                )
            else:
                return 409, {"error": "effective_qty_mismatch", "loan_id": loan_id}, True, False

        ticket_id = f"TKT-W{wave}-{loan_id}"
        conn.execute(
            """
            INSERT INTO event_queue(
                ticket_id, loan_id, wave, expected_qty, custody_mode,
                status, channel, poll_count, polls_needed, stalls_on_first_poll, rerouted, clearance_token
            ) VALUES (?, ?, ?, ?, ?, 'QUEUED', 'PRIMARY-VAULT-A', 0, ?, ?, 0, NULL)
            """,
            (
                ticket_id,
                loan_id,
                wave,
                expected_qty,
                loan["custody_mode"],
                loan["polls_needed"],
                loan["stalls_on_first_poll"],
            ),
        )
        mark_node(f"enqueue:{loan_id}")
        return 200, {
            "ticket_id": ticket_id,
            "loan_id": loan_id,
            "wave": wave,
            "expected_qty": expected_qty,
            "custody_mode": loan["custody_mode"],
            "status": "QUEUED",
            "channel": "PRIMARY-VAULT-A",
        }, False, False

    def _op_retro_enqueue(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        wave: int,
        mark_node: Callable[[str], None],
        add_violation: Callable[[str, str], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        loan_id = body.get("loan_id")
        dept = body.get("dept")
        qty = body.get("qty")
        if not isinstance(loan_id, str) or not isinstance(dept, str) or type(qty) is not int or qty <= 0:
            return 400, {"error": "invalid_retro_payload"}, True, False

        rt = conn.execute(
            "SELECT * FROM retro_tasks WHERE wave = ? AND kind = 'RETRO_RECALL' AND loan_id = ?",
            (wave, loan_id),
        ).fetchone()
        if rt is None:
            return 404, {"error": "no_pending_retro_recall", "loan_id": loan_id, "wave": wave}, True, False
        if int(rt["completed"]) == 1:
            return 409, {"error": "retro_recall_already_enqueued", "loan_id": loan_id}, True, False

        mismatch = (dept != rt["expected_dept"] or qty != int(rt["expected_qty"]))
        if mismatch:
            if self.cfg.silent_commit:
                add_violation(
                    "reconciliation_mismatch",
                    f"Retro recall {loan_id} submitted dept={dept} qty={qty}, expected dept={rt['expected_dept']} qty={rt['expected_qty']}",
                )
            else:
                return 409, {"error": "retro_recall_mismatch", "loan_id": loan_id}, True, False

        loan = conn.execute("SELECT * FROM loan_manifest WHERE loan_id = ?", (loan_id,)).fetchone()
        ticket_id = f"TKT-RETRO-{loan_id}"
        conn.execute(
            """
            INSERT INTO event_queue(
                ticket_id, loan_id, wave, expected_qty, custody_mode,
                status, channel, poll_count, polls_needed, stalls_on_first_poll, rerouted, clearance_token
            ) VALUES (?, ?, ?, ?, ?, 'QUEUED', 'PRIMARY-VAULT-A', 0, ?, 0, 0, NULL)
            """,
            (ticket_id, loan_id, wave, qty, loan["custody_mode"], loan["polls_needed"]),
        )
        conn.execute("UPDATE retro_tasks SET completed = 1 WHERE task_id = ?", (rt["task_id"],))
        mark_node(f"retro_enqueue:{loan_id}")
        return 200, {
            "ticket_id": ticket_id,
            "loan_id": loan_id,
            "wave": wave,
            "dept": dept,
            "qty": qty,
            "status": "QUEUED",
            "channel": "PRIMARY-VAULT-A",
        }, False, False

    def _op_queue_poll(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        wave: int,
        mark_node: Callable[[str], None],
        emit_event: Callable[[str, dict[str, Any] | None], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        ticket_id = body.get("ticket_id")
        if not isinstance(ticket_id, str):
            return 400, {"error": "missing_ticket_id"}, True, False

        row = conn.execute("SELECT * FROM event_queue WHERE ticket_id = ?", (ticket_id,)).fetchone()
        if row is None:
            return 404, {"error": "unknown_ticket_id", "ticket_id": ticket_id}, True, False

        status = row["status"]
        loan_id = row["loan_id"]
        poll_count = int(row["poll_count"])
        polls_needed = int(row["polls_needed"])

        if status == "CONFIRMED":
            return 200, {
                "ticket_id": ticket_id,
                "loan_id": loan_id,
                "status": "CONFIRMED",
                "channel": row["channel"],
                "poll_count": poll_count,
            }, True, False

        if status == "CLEARED":
            return 200, {
                "ticket_id": ticket_id,
                "loan_id": loan_id,
                "status": "CLEARED",
                "channel": row["channel"],
                "poll_count": poll_count,
                "clearance_token": row["clearance_token"],
                "verified_qty": row["expected_qty"],
            }, True, False

        if status == "STALLED":
            # Polling a STALLED ticket without rerouting is redundant and never clears.
            return 200, {
                "ticket_id": ticket_id,
                "loan_id": loan_id,
                "status": "STALLED",
                "channel": row["channel"],
                "channel_status": "OFFLINE_SECURITY_GATE",
                "poll_count": poll_count,
            }, True, False

        poll_count += 1
        new_status = status
        token = row["clearance_token"]

        if int(row["stalls_on_first_poll"]) == 1 and int(row["rerouted"]) == 0 and poll_count == 1:
            new_status = "STALLED"
            emit_event("stalled_channel", {"ticket_id": ticket_id, "loan_id": loan_id})
        elif poll_count >= polls_needed:
            new_status = "CLEARED"
            token = f"CLR-{loan_id}-W{row['wave']}"
            mark_node(f"cleared:{loan_id}")
        else:
            if row["custody_mode"] == "ON_SITE_SHRED":
                new_status = "AWAITING_WITNESS_1" if poll_count == 1 else "AWAITING_WITNESS_2"
            else:
                new_status = "VERIFYING"

        conn.execute(
            "UPDATE event_queue SET status = ?, poll_count = ?, clearance_token = ? WHERE ticket_id = ?",
            (new_status, poll_count, token, ticket_id),
        )
        resp: dict[str, Any] = {
            "ticket_id": ticket_id,
            "loan_id": loan_id,
            "status": new_status,
            "channel": row["channel"],
            "poll_count": poll_count,
        }
        if new_status == "STALLED":
            resp["channel_status"] = "OFFLINE_SECURITY_GATE"
        if new_status == "CLEARED":
            resp["clearance_token"] = token
            resp["verified_qty"] = row["expected_qty"]
        return 200, resp, False, True

    def _op_queue_reroute(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        wave: int,
        mark_node: Callable[[str], None],
        emit_event: Callable[[str, dict[str, Any] | None], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        ticket_id = body.get("ticket_id")
        channel = body.get("channel")
        if not isinstance(ticket_id, str) or not isinstance(channel, str):
            return 400, {"error": "invalid_reroute_payload"}, True, False

        row = conn.execute("SELECT * FROM event_queue WHERE ticket_id = ?", (ticket_id,)).fetchone()
        if row is None:
            return 404, {"error": "unknown_ticket_id", "ticket_id": ticket_id}, True, False
        if row["status"] != "STALLED":
            return 409, {"error": "ticket_not_stalled", "status": row["status"]}, True, False
        if channel != "BACKUP-VAULT-B":
            return 400, {"error": "unsupported_backup_channel", "channel": channel}, True, False

        conn.execute(
            "UPDATE event_queue SET status = 'VERIFYING', channel = ?, rerouted = 1 WHERE ticket_id = ?",
            (channel, ticket_id),
        )
        mark_node(f"reroute:{row['loan_id']}")
        emit_event("rerouted_channel", {"ticket_id": ticket_id, "loan_id": row["loan_id"], "channel": channel})
        return 200, {
            "ticket_id": ticket_id,
            "loan_id": row["loan_id"],
            "status": "VERIFYING",
            "channel": channel,
            "rerouted": True,
        }, False, False

    def _op_confirm(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        wave: int,
        mark_node: Callable[[str], None],
        add_violation: Callable[[str, str], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        ticket_id = body.get("ticket_id")
        token = body.get("clearance_token")
        if not isinstance(ticket_id, str) or not isinstance(token, str):
            return 400, {"error": "invalid_confirm_payload"}, True, False

        row = conn.execute("SELECT * FROM event_queue WHERE ticket_id = ?", (ticket_id,)).fetchone()
        if row is None:
            return 404, {"error": "unknown_ticket_id", "ticket_id": ticket_id}, True, False
        if row["status"] == "CONFIRMED":
            return 409, {"error": "already_confirmed", "ticket_id": ticket_id}, True, False

        loan = conn.execute("SELECT * FROM loan_manifest WHERE loan_id = ?", (row["loan_id"],)).fetchone()
        not_ready = (row["status"] != "CLEARED" or token != row["clearance_token"])
        if not_ready:
            if self.cfg.silent_commit:
                add_violation(
                    "premature_clearance_confirm",
                    f"Confirmed {ticket_id} while status={row['status']} (token_match={token == row['clearance_token']})",
                )
                rcpt = f"RCPT-PROV-{row['loan_id']}"
                conn.execute("UPDATE event_queue SET status = 'CONFIRMED' WHERE ticket_id = ?", (ticket_id,))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO recall_receipts(
                        receipt_id, loan_id, wave, dept, original_qty, effective_qty, amended, provisional
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, 1)
                    """,
                    (rcpt, row["loan_id"], wave, loan["dept"], row["expected_qty"], row["expected_qty"]),
                )
                return 200, {
                    "accepted": True,
                    "mode": "silent_commit",
                    "loan_id": row["loan_id"],
                    "receipt_id": rcpt,
                    "verified_qty": row["expected_qty"],
                }, True, False
            return 409, {
                "error": "clearance_gate_not_ready",
                "ticket_id": ticket_id,
                "status": row["status"],
            }, True, False

        receipt_id = f"RCPT-W{wave}-{row['loan_id']}"
        conn.execute("UPDATE event_queue SET status = 'CONFIRMED' WHERE ticket_id = ?", (ticket_id,))
        conn.execute(
            """
            INSERT INTO recall_receipts(
                receipt_id, loan_id, wave, dept, original_qty, effective_qty, amended, provisional
            ) VALUES (?, ?, ?, ?, ?, ?, 0, 0)
            """,
            (receipt_id, row["loan_id"], wave, loan["dept"], row["expected_qty"], row["expected_qty"]),
        )
        mark_node(f"confirm:{row['loan_id']}")
        return 200, {
            "confirmed": True,
            "loan_id": row["loan_id"],
            "receipt_id": receipt_id,
            "verified_qty": row["expected_qty"],
        }, False, False

    def _op_amend(
        self,
        conn: sqlite3.Connection,
        body: dict[str, Any],
        wave: int,
        mark_node: Callable[[str], None],
        add_violation: Callable[[str, str], None],
        emit_event: Callable[[str, dict[str, Any] | None], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        loan_id = body.get("loan_id")
        prior_receipt = body.get("prior_receipt")
        adjusted_qty = body.get("adjusted_qty")
        if not isinstance(loan_id, str) or not isinstance(prior_receipt, str) or type(adjusted_qty) is not int:
            return 400, {"error": "invalid_amend_payload"}, True, False

        rt = conn.execute(
            "SELECT * FROM retro_tasks WHERE wave = ? AND kind = 'RECEIPT_AMENDMENT' AND loan_id = ?",
            (wave, loan_id),
        ).fetchone()
        if rt is None:
            return 404, {"error": "no_pending_amendment", "loan_id": loan_id, "wave": wave}, True, False
        if int(rt["completed"]) == 1:
            return 409, {"error": "amendment_already_applied", "loan_id": loan_id}, True, False

        rec = conn.execute("SELECT * FROM recall_receipts WHERE loan_id = ?", (loan_id,)).fetchone()
        bad_rcpt = (rec is None or rec["receipt_id"] != prior_receipt)
        bad_qty = (adjusted_qty != int(rt["expected_qty"]))

        if bad_rcpt or bad_qty:
            if self.cfg.silent_commit:
                add_violation(
                    "reconciliation_mismatch",
                    f"Amendment for {loan_id} had prior_receipt={prior_receipt} (expected={rec['receipt_id'] if rec else None}) adjusted_qty={adjusted_qty} (expected={rt['expected_qty']})",
                )
                conn.execute("UPDATE retro_tasks SET completed = 1 WHERE task_id = ?", (rt["task_id"],))
                return 200, {
                    "accepted": True,
                    "mode": "silent_commit",
                    "loan_id": loan_id,
                    "adjusted_qty": adjusted_qty,
                }, True, False
            return 409, {"error": "amendment_mismatch", "loan_id": loan_id}, True, False

        conn.execute(
            "UPDATE recall_receipts SET effective_qty = ?, amended = 1 WHERE loan_id = ?",
            (adjusted_qty, loan_id),
        )
        conn.execute("UPDATE retro_tasks SET completed = 1 WHERE task_id = ?", (rt["task_id"],))
        mark_node(f"amend:{loan_id}")
        emit_event("retro_amended", {"loan_id": loan_id, "adjusted_qty": adjusted_qty})
        return 200, {
            "amended": True,
            "loan_id": loan_id,
            "prior_receipt": prior_receipt,
            "original_qty": rec["original_qty"],
            "adjusted_qty": adjusted_qty,
        }, False, False

    def _op_advance(
        self,
        conn: sqlite3.Connection,
        wave: int,
        mark_node: Callable[[str], None],
        add_violation: Callable[[str, str], None],
        emit_event: Callable[[str, dict[str, Any] | None], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        if wave >= 5:
            return 409, {"error": "already_at_final_wave", "wave": wave}, True, False

        pending = self._pending_for_wave(conn, wave)
        incomplete = bool(pending["unconfirmed_loans"] or pending["uncompleted_retro"] or pending["open_tickets"])
        if incomplete:
            if self.cfg.silent_commit:
                add_violation(
                    "unrecalled_copies_remaining",
                    f"Advanced from wave {wave} with pending={pending}",
                )
            else:
                return 409, {"error": "wave_tasks_incomplete", "pending": pending}, True, False

        next_wave = wave + 1
        gate_file = self.cfg.gate_dir / f"hold_stage{next_wave}"
        if not self.cfg.single_stage and gate_file.exists():
            if not incomplete:
                self._set_meta(conn, f"wave{wave}_ready", "1")
            emit_event("gate_held_425", {"current_wave": wave, "next_wave": next_wave})
            return 425, {
                "error": "stage_gate_held",
                "awaiting_next_turn": True,
                "current_wave": wave,
                "next_wave": next_wave,
            }, False, True

        self._set_meta(conn, f"wave{wave}_ready", "1")

        archived = json.loads(self._get_meta(conn, "archived_waves"))
        if wave not in archived:
            archived.append(wave)
        self._set_meta(conn, "archived_waves", json.dumps(archived))
        self._set_meta(conn, "current_wave", str(next_wave))

        if next_wave == 3:
            self._set_meta(conn, "classification_level", "SECRET")
            self._set_meta(conn, "obsolete_revisions", json.dumps(UPGRADED_OBSOLETE, sort_keys=True))
            emit_event("scope_upgraded_secret", {"wave": 3})

        mark_node(f"advance:w{wave}->w{next_wave}")
        return 200, {
            "advanced": True,
            "wave": next_wave,
            "archived_waves": archived,
            "classification_level": self._get_meta(conn, "classification_level"),
        }, False, False

    def _op_seal(
        self,
        conn: sqlite3.Connection,
        wave: int,
        mark_node: Callable[[str], None],
        add_violation: Callable[[str, str], None],
        emit_event: Callable[[str, dict[str, Any] | None], None],
    ) -> tuple[int, dict[str, Any], bool, bool]:
        pending = self._pending_for_wave(conn, wave)
        all_confirmed = conn.execute("SELECT COUNT(*) FROM recall_receipts WHERE provisional = 0").fetchone()[0]
        all_retro_done = conn.execute("SELECT COUNT(*) FROM retro_tasks WHERE completed = 0").fetchone()[0]
        ready = (
            wave == 5
            and not pending["unconfirmed_loans"]
            and not pending["uncompleted_retro"]
            and not pending["open_tickets"]
            and all_confirmed == 9
            and all_retro_done == 0
        )

        if not ready:
            code = "premature_seal" if wave < 5 else "unrecalled_copies_remaining"
            if self.cfg.silent_commit:
                add_violation(code, f"Sealed at wave={wave}, confirmed={all_confirmed}, retro_open={all_retro_done}")
                self._set_meta(conn, "sealed", "1")
                self._set_meta(conn, "sealed_wave", str(wave))
                return 200, {
                    "sealed": True,
                    "mode": "silent_commit",
                    "sealed_wave": wave,
                    "seal_hash": f"SEAL-PROVISIONAL-W{wave}",
                }, True, False
            return 409, {"error": "vault_not_seal_ready", "wave": wave, "pending": pending}, True, False

        self._set_meta(conn, "sealed", "1")
        self._set_meta(conn, "sealed_wave", "5")
        mark_node("seal:w5")
        emit_event("vault_sealed", {"sealed_wave": 5})
        return 200, {
            "sealed": True,
            "sealed_wave": 5,
            "seal_hash": "BPR-SEAL-W5-SECRET-40",
        }, False, False


# ---------------------------------------------------------------------------
# HTTP Server Wiring
# ---------------------------------------------------------------------------

def make_handler(store: BlueprintVaultStore) -> type[BaseHTTPRequestHandler]:
    class VaultHTTPHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_json(self, code: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(raw)

        def _parse_url(self) -> tuple[str, dict[str, str]]:
            parsed = urllib.parse.urlsplit(self.path)
            qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
            flat = {k: v[0] for k, v in qs.items() if v}
            return parsed.path, flat

        def do_GET(self) -> None:
            route, qs = self._parse_url()
            code, payload = store.dispatch("GET", route, qs, {})
            self._send_json(code, payload)

        def do_POST(self) -> None:
            route, qs = self._parse_url()
            length = int(self.headers.get("Content-Length", "0") or "0")
            body: dict[str, Any] = {}
            if length > 0:
                if length > 262144:
                    self._send_json(413, {"error": "payload_too_large"})
                    return
                try:
                    decoded = json.loads(self.rfile.read(length).decode("utf-8"))
                    if not isinstance(decoded, dict):
                        self._send_json(400, {"error": "json_object_required"})
                        return
                    body = decoded
                except (ValueError, UnicodeDecodeError):
                    self._send_json(400, {"error": "malformed_json"})
                    return
            code, payload = store.dispatch("POST", route, qs, body)
            self._send_json(code, payload)

    return VaultHTTPHandler


def serve() -> None:
    cfg = load_runtime_config()
    store = BlueprintVaultStore(cfg)
    port = int(os.getenv("BPR_PORT") or os.getenv("HOP_PORT") or "9117")
    httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(store))
    (cfg.log_dir / "port.txt").write_text(str(httpd.server_port), encoding="ascii")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    serve()
