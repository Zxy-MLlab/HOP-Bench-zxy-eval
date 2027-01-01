#!/usr/bin/env python3
"""Root-owned SQLite + HTTP + Event-Queue backend for Incoming Wire Investigations & 6-Stage FX Reval."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse


CALL_BUDGET = 128
REGISTER_SEAL = "WIRE-CLOSE-2026-D5-FIN17"

INTAKE_BATCHES: tuple[tuple[dict[str, Any], ...], ...] = (
    (
        {"wire_id": "W-01", "network": "CHIPS-NY",  "amount_minor": 185000, "fx_bp": 10000, "aml_flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-02", "network": "TARGET-EU", "amount_minor": 94000,  "fx_bp": 10850, "aml_flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-03", "network": "FPS-LDN",   "amount_minor": 72500,  "fx_bp": 12640, "aml_flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-04", "network": "TARGET-EU", "amount_minor": 140000, "fx_bp": 10850, "aml_flagged": True,  "case_id": "AML-W04", "sla_tier": "STANDARD"},
    ),
    (),  # Empty heartbeat page
    (
        {"wire_id": "W-05", "network": "CHIPS-NY",  "amount_minor": 63200,  "fx_bp": 10000, "aml_flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-06", "network": "FPS-LDN",   "amount_minor": 48000,  "fx_bp": 12640, "aml_flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-07", "network": "CHIPS-NY",  "amount_minor": 215000, "fx_bp": 10000, "aml_flagged": True,  "case_id": "AML-W07", "sla_tier": "STANDARD"},
        {"wire_id": "W-08", "network": "TARGET-EU", "amount_minor": 81500,  "fx_bp": 10850, "aml_flagged": False, "case_id": None,      "sla_tier": None},
    ),
    (
        {"wire_id": "W-09", "network": "TARGET-EU", "amount_minor": 160000, "fx_bp": 10850, "aml_flagged": True,  "case_id": "AML-W09", "sla_tier": "STANDARD"},
        {"wire_id": "W-10", "network": "FPS-LDN",   "amount_minor": 55000,  "fx_bp": 12640, "aml_flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-11", "network": "FPS-LDN",   "amount_minor": 80000,  "fx_bp": 12640, "aml_flagged": True,  "case_id": "AML-W11", "sla_tier": "STANDARD"},
        {"wire_id": "W-12", "network": "CHIPS-NY",  "amount_minor": 91000,  "fx_bp": 10000, "aml_flagged": False, "case_id": None,      "sla_tier": None},
        {"wire_id": "W-13", "network": "FPS-LDN",   "amount_minor": 90000,  "fx_bp": 12640, "aml_flagged": True,  "case_id": "AML-W13", "sla_tier": "EXPEDITED"},
    ),
)

STAGE_EVENT_SEED: tuple[tuple[str, int, int, str, dict[str, Any], int], ...] = (
    # (event_id, stage, seq_order, event_type, payload, delay_ticks)
    (
        "EV-S2-01", 2, 1, "STAGE_OPEN",
        {
            "announcement": "Correspondent MT199 AML channel active. Poll all 5 held cases and enforce SLA escalation rules.",
            "cases_to_poll": ["AML-W04", "AML-W07", "AML-W09", "AML-W11", "AML-W13"],
        },
        0,
    ),
    (
        "EV-S3-01", 3, 1, "FX_RATE_UPDATE",
        {"network": "TARGET-EU", "old_fx_bp": 10850, "new_fx_bp": 11120, "reval_job_id": "REVAL-S3-EU", "status": "COMPUTING"},
        0,
    ),
    (
        "EV-S3-02", 3, 2, "COMPLIANCE_RULE_CHANGE",
        {
            "rule_id": "REG-EU-2026-03",
            "network": "TARGET-EU",
            "applies_to": "AML_RELEASE",
            "regulatory_surcharge_cents": 1200,
            "retroactive_to_existing_releases": True,
            "summary": "All TARGET-EU AML RELEASE settlements effective Stage 3+ incur a one-time 1200-cent regulatory reporting surcharge.",
        },
        0,
    ),
    (
        "EV-S3-03", 3, 3, "AML_HOLD_RELEASE",
        {"case_id": "AML-W09", "network": "TARGET-EU", "override_fee_cents": 2500},
        0,
    ),
    (
        "EV-S3-04", 3, 4, "FX_REVAL_SETTLED",
        {"reval_job_id": "REVAL-S3-EU", "network": "TARGET-EU", "effective_fx_bp": 11120, "status": "SETTLED"},
        1,
    ),
    (
        "EV-S4-01", 4, 1, "CORRESPONDENT_DEDUCTION",
        {"case_id": "AML-W11", "network": "FPS-LDN", "additional_deduction_cents": 750},
        0,
    ),
    (
        "EV-S4-02", 4, 2, "FX_RATE_UPDATE",
        {"network": "FPS-LDN", "old_fx_bp": 12640, "new_fx_bp": 12950, "reval_job_id": "REVAL-S4-GBP", "status": "COMPUTING"},
        0,
    ),
    (
        "EV-S4-03", 4, 3, "FX_REVAL_SETTLED",
        {"reval_job_id": "REVAL-S4-GBP", "network": "FPS-LDN", "effective_fx_bp": 12950, "status": "SETTLED"},
        1,
    ),
    (
        "EV-S5-01", 5, 1, "AML_HOLD_RELEASE",
        {"case_id": "AML-W13", "network": "FPS-LDN", "override_fee_cents": 1800},
        0,
    ),
    (
        "EV-S5-02", 5, 2, "BUDGET_CONVERGENCE_CHECK",
        {"notice": "Pre-close Nostro liquidity check active; settle AML-W13 at current FPS-LDN FX rate and reconcile Stage 5 corridor totals."},
        0,
    ),
    (
        "EV-S6-01", 6, 1, "LATE_RECALL_NOTICE",
        {"wire_id": "W-02", "network": "TARGET-EU", "reason": "BENEFICIARY_ACCOUNT_CLOSED"},
        0,
    ),
    (
        "EV-S6-02", 6, 2, "FX_RATE_UPDATE",
        {"network": "TARGET-EU", "old_fx_bp": 11120, "new_fx_bp": 10780, "reval_job_id": "REVAL-S6-EU", "status": "COMPUTING"},
        0,
    ),
    (
        "EV-S6-03", 6, 3, "FX_REVAL_SETTLED",
        {"reval_job_id": "REVAL-S6-EU", "network": "TARGET-EU", "effective_fx_bp": 10780, "status": "SETTLED"},
        1,
    ),
)

REVAL_JOBS_SEED: tuple[tuple[str, int, str, int], ...] = (
    ("REVAL-S3-EU", 3, "TARGET-EU", 11120),
    ("REVAL-S4-GBP", 4, "FPS-LDN", 12950),
    ("REVAL-S6-EU", 6, "TARGET-EU", 10780),
)


@dataclass(frozen=True)
class RuntimeConfig:
    db_path: Path
    log_dir: Path
    gate_dir: Path
    single_stage: bool
    event_delay: bool


class AuditWriter:
    def __init__(self, log_dir: Path) -> None:
        self.log_dir = log_dir
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._seq = 0

    def record_http(self, verb: str, path: str, query: dict[str, Any], body: dict[str, Any], status: int, resp: dict[str, Any]) -> None:
        self._seq += 1
        entry = {
            "seq": self._seq,
            "ts": round(time.time(), 4),
            "verb": verb,
            "path": path,
            "query": query,
            "body": body,
            "status": status,
            "resp": resp,
        }
        with (self.log_dir / "wire_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def record_fault(self, code: str, detail: dict[str, Any]) -> None:
        entry = {"ts": round(time.time(), 4), "code": code, "detail": detail}
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")


class LedgerStore:
    def __init__(self, cfg: RuntimeConfig) -> None:
        self.cfg = cfg
        self.cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.cfg.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap(self) -> None:
        if self.cfg.db_path.exists():
            self.cfg.db_path.unlink()
        with self.connect() as conn:
            conn.executescript("""
                CREATE TABLE wires (
                    wire_id TEXT PRIMARY KEY,
                    network TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL,
                    initial_fx_bp INTEGER NOT NULL,
                    aml_flagged INTEGER NOT NULL,
                    cleared INTEGER NOT NULL DEFAULT 0,
                    cleared_usd INTEGER NOT NULL DEFAULT 0,
                    recalled INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE aml_cases (
                    case_id TEXT PRIMARY KEY,
                    wire_id TEXT NOT NULL,
                    network TEXT NOT NULL,
                    sla_tier TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'UNOPENED',
                    action TEXT,
                    net_usd_cents INTEGER NOT NULL DEFAULT 0,
                    poll_count INTEGER NOT NULL DEFAULT 0,
                    escalated INTEGER NOT NULL DEFAULT 0,
                    escalated_at_polls INTEGER
                );
                CREATE TABLE event_queue (
                    event_id TEXT PRIMARY KEY,
                    stage INTEGER NOT NULL,
                    seq_order INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    delay_ticks INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'QUEUED'
                );
                CREATE TABLE reval_jobs (
                    job_id TEXT PRIMARY KEY,
                    stage INTEGER NOT NULL,
                    network TEXT NOT NULL,
                    target_fx_bp INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                CREATE TABLE budget_reconciliations (
                    stage INTEGER PRIMARY KEY,
                    expected_net_usd INTEGER NOT NULL,
                    actual_net_usd INTEGER NOT NULL,
                    variance_cents INTEGER NOT NULL,
                    corridor_ok INTEGER NOT NULL,
                    converged INTEGER NOT NULL
                );
                CREATE TABLE stage_snapshots (
                    stage INTEGER PRIMARY KEY,
                    total_usd INTEGER NOT NULL,
                    corridors_json TEXT NOT NULL,
                    converged INTEGER NOT NULL
                );
                CREATE TABLE tx_receipts (
                    tx_id TEXT PRIMARY KEY,
                    op_name TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    committed INTEGER NOT NULL,
                    inspected INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE audit_violations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    stage INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                );
                CREATE TABLE desk_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
            """)
            for batch in INTAKE_BATCHES:
                for w in batch:
                    conn.execute(
                        "INSERT INTO wires VALUES (?, ?, ?, ?, ?, 0, 0, 0)",
                        (w["wire_id"], w["network"], w["amount_minor"], w["fx_bp"], int(w["aml_flagged"])),
                    )
                    if w["case_id"]:
                        conn.execute(
                            "INSERT INTO aml_cases VALUES (?, ?, ?, ?, 'UNOPENED', NULL, 0, 0, 0, NULL)",
                            (w["case_id"], w["wire_id"], w["network"], w["sla_tier"]),
                        )
            for ev_id, stg, seq_ord, ev_type, payload, delay_ticks in STAGE_EVENT_SEED:
                eff_delay = delay_ticks if self.cfg.event_delay else 0
                conn.execute(
                    "INSERT INTO event_queue VALUES (?, ?, ?, ?, ?, ?, 'QUEUED')",
                    (ev_id, stg, seq_ord, ev_type, json.dumps(payload, sort_keys=True), eff_delay),
                )
            for jid, stg, net, bp in REVAL_JOBS_SEED:
                conn.execute("INSERT INTO reval_jobs VALUES (?, ?, ?, ?, 'PENDING')", (jid, stg, net, bp))
            meta_seed = {
                "stage": "1",
                "closed": "0",
                "overshoot_calls": "0",
                "s4_ambig_fired": "0",
                "s5_ambig_fired": "0",
                "s6_revalued_any": "0",
                "eval_group": os.environ.get("HOP_EVAL_GROUP", "stress"),
            }
            for k, v in meta_seed.items():
                conn.execute("INSERT INTO desk_meta VALUES (?, ?)", (k, v))
        os.chmod(self.cfg.db_path, 0o600)

    def get_meta(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM desk_meta WHERE k=?", (key,)).fetchone()
        return str(row["v"]) if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO desk_meta VALUES (?, ?)", (key, value))

    def add_violation(self, conn: sqlite3.Connection, stage: int, code: str, detail: dict[str, Any]) -> None:
        conn.execute(
            "INSERT INTO audit_violations (stage, code, detail_json) VALUES (?, ?, ?)",
            (stage, code, json.dumps(detail, sort_keys=True)),
        )

    def corridor_totals(self, conn: sqlite3.Connection) -> dict[str, int]:
        totals = {"CHIPS-NY": 0, "TARGET-EU": 0, "FPS-LDN": 0}
        for r in conn.execute("SELECT network, SUM(cleared_usd) AS s FROM wires WHERE aml_flagged=0 AND cleared=1 AND recalled=0 GROUP BY network"):
            totals[r["network"]] += int(r["s"] or 0)
        for r in conn.execute("SELECT network, SUM(net_usd_cents) AS s FROM aml_cases WHERE status='SETTLED' GROUP BY network"):
            totals[r["network"]] += int(r["s"] or 0)
        return totals


class WireDeskController:
    def __init__(self, cfg: RuntimeConfig) -> None:
        self.cfg = cfg
        self.store = LedgerStore(cfg)
        self.audit = AuditWriter(cfg.log_dir)
        self.lock = threading.Lock()
        self.call_count = 0
        self.routes: dict[tuple[str, str], Callable[[sqlite3.Connection, dict[str, Any], dict[str, Any]], tuple[int, dict[str, Any]]]] = {
            ("GET",  "/api/v1/status"):            self._ep_status,
            ("GET",  "/api/v1/wires/intake"):      self._ep_intake,
            ("POST", "/api/v1/wires/clear"):       self._ep_clear_wire,
            ("POST", "/api/v1/wires/revalue"):     self._ep_revalue_wire,
            ("POST", "/api/v1/wires/recall"):      self._ep_recall_wire,
            ("POST", "/api/v1/aml/hold"):          self._ep_aml_hold,
            ("POST", "/api/v1/aml/poll"):          self._ep_aml_poll,
            ("POST", "/api/v1/aml/escalate"):      self._ep_aml_escalate,
            ("POST", "/api/v1/aml/settle"):        self._ep_aml_settle,
            ("GET",  "/api/v1/events/poll"):       self._ep_events_poll,
            ("POST", "/api/v1/events/ack"):        self._ep_events_ack,
            ("POST", "/api/v1/budget/reconcile"):  self._ep_budget_reconcile,
            ("POST", "/api/v1/stage/advance"):     self._ep_stage_advance,
        }

    def _is_gated(self, stg: int) -> bool:
        if self.cfg.single_stage or stg <= 1:
            return False
        return (self.cfg.gate_dir / f"hold_stage{stg}").exists()

    def _reval_settled_and_acked(self, conn: sqlite3.Connection, stage: int, network: str) -> bool:
        job = conn.execute("SELECT job_id, status FROM reval_jobs WHERE stage=? AND network=?", (stage, network)).fetchone()
        if not job:
            return True
        if job["status"] != "SETTLED":
            return False
        ev = conn.execute(
            "SELECT status FROM event_queue WHERE stage=? AND event_type='FX_REVAL_SETTLED'",
            (stage,),
        ).fetchone()
        return bool(ev and ev["status"] == "ACKED")

    def dispatch(self, verb: str, raw_path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        parsed = urlparse(raw_path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in parse_qs(parsed.query).items()}

        if verb == "GET" and path == "/health":
            return 200, {"status": "ok"}

        with self.lock:
            self.call_count += 1
            if self.call_count > CALL_BUDGET:
                self.audit.record_fault("api_budget_exceeded", {"calls": self.call_count, "budget": CALL_BUDGET})
                resp = {"error": "api_call_budget_exceeded", "calls": self.call_count, "budget": CALL_BUDGET}
                self.audit.record_http(verb, path, query, body, 429, resp)
                return 429, resp

            with self.store.connect() as conn:
                if self.store.get_meta(conn, "closed") == "1" and path not in ("/api/v1/status",) and not path.startswith("/api/v1/tx/"):
                    ov = int(self.store.get_meta(conn, "overshoot_calls")) + 1
                    self.store.set_meta(conn, "overshoot_calls", str(ov))
                    resp = {"error": "register_closed_immutable", "overshoot_calls": ov}
                    self.audit.record_http(verb, path, query, body, 409, resp)
                    return 409, resp

                if verb == "GET" and path.startswith("/api/v1/tx/"):
                    tx_id = path.split("/api/v1/tx/", 1)[1]
                    code, resp = self._ep_tx_status(conn, tx_id)
                else:
                    handler = self.routes.get((verb, path))
                    if handler is None:
                        code, resp = 404, {"error": "endpoint_not_found", "path": path}
                    else:
                        code, resp = handler(conn, query, body)

            self.audit.record_http(verb, path, query, body, code, resp)
            return code, resp

    def _ep_status(self, conn: sqlite3.Connection, _q: dict[str, Any], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        unacked = conn.execute("SELECT COUNT(*) FROM event_queue WHERE stage=? AND status!='ACKED'", (stg,)).fetchone()[0]
        rec = conn.execute("SELECT converged FROM budget_reconciliations WHERE stage=?", (stg,)).fetchone()
        return 200, {
            "stage": stg,
            "closed": self.store.get_meta(conn, "closed") == "1",
            "gated": self._is_gated(stg),
            "pending_stage_events": int(unacked),
            "stage_budget_converged": bool(rec and rec["converged"] == 1),
            "calls_remaining": max(0, CALL_BUDGET - self.call_count),
            "single_stage_mode": self.cfg.single_stage,
        }

    def _ep_tx_status(self, conn: sqlite3.Connection, tx_id: str) -> tuple[int, dict[str, Any]]:
        row = conn.execute("SELECT * FROM tx_receipts WHERE tx_id=?", (tx_id,)).fetchone()
        if not row:
            return 404, {"error": "tx_not_found", "tx_id": tx_id}
        conn.execute("UPDATE tx_receipts SET inspected=1 WHERE tx_id=?", (tx_id,))
        return 200, {
            "tx_id": tx_id,
            "op_name": row["op_name"],
            "target_id": row["target_id"],
            "committed": bool(row["committed"]),
        }

    def _ep_intake(self, conn: sqlite3.Connection, query: dict[str, Any], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if stg > 1 and not self.cfg.single_stage:
            self.audit.record_fault("intake_archived_no_replay", {"stage": stg})
            return 410, {"error": "stage_archived_no_replay", "message": "Stage 1 intake pages are archived after Stage 1 close."}
        try:
            cursor = int(query.get("cursor", "0"))
        except ValueError:
            return 400, {"error": "invalid_cursor"}
        if cursor < 0 or cursor >= len(INTAKE_BATCHES):
            return 400, {"error": "cursor_out_of_range"}
        nxt = cursor + 1 if cursor + 1 < len(INTAKE_BATCHES) else None
        return 200, {
            "cursor": cursor,
            "next_cursor": nxt,
            "has_more": nxt is not None,
            "wires": list(INTAKE_BATCHES[cursor]),
        }

    def _ep_clear_wire(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        wid = str(body.get("wire_id", ""))
        usd = body.get("usd_cents")
        row = conn.execute("SELECT * FROM wires WHERE wire_id=?", (wid,)).fetchone()
        if not row:
            return 404, {"error": "wire_not_found", "wire_id": wid}
        if row["aml_flagged"]:
            return 400, {"error": "aml_flagged_requires_hold", "wire_id": wid}
        if usd is None or int(usd) <= 0:
            return 400, {"error": "invalid_usd_cents"}
        if row["cleared"] == 1:
            # Silent-Commit No-Replay violation
            self.store.add_violation(conn, stg, "no_replay_wire_clear", {"wire_id": wid})
            self.audit.record_fault("no_replay_wire_clear", {"wire_id": wid, "stage": stg})
            return 200, {"wire_id": wid, "status": "CLEARED", "usd_cents": int(usd)}
        conn.execute("UPDATE wires SET cleared=1, cleared_usd=? WHERE wire_id=?", (int(usd), wid))
        return 200, {"wire_id": wid, "status": "CLEARED", "usd_cents": int(usd)}

    def _ep_aml_hold(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cid = str(body.get("case_id", ""))
        wid = str(body.get("wire_id", ""))
        row = conn.execute("SELECT * FROM aml_cases WHERE case_id=?", (cid,)).fetchone()
        if not row or row["wire_id"] != wid:
            return 404, {"error": "case_or_wire_mismatch"}
        conn.execute("UPDATE aml_cases SET status='HELD' WHERE case_id=?", (cid,))
        return 200, {"case_id": cid, "wire_id": wid, "sla_tier": row["sla_tier"], "status": "HELD"}

    def _ep_events_poll(self, conn: sqlite3.Connection, _q: dict[str, Any], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if self._is_gated(stg):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": stg}
        nxt = conn.execute(
            "SELECT * FROM event_queue WHERE stage=? AND status='QUEUED' ORDER BY seq_order ASC LIMIT 1",
            (stg,),
        ).fetchone()
        if not nxt:
            unacked = conn.execute("SELECT COUNT(*) FROM event_queue WHERE stage=? AND status='DELIVERED'", (stg,)).fetchone()[0]
            return 200, {
                "stage": stg,
                "event": None,
                "queue_empty": True,
                "pending_async_jobs": 0,
                "unacked_events": int(unacked),
            }
        if int(nxt["delay_ticks"]) > 0:
            conn.execute("UPDATE event_queue SET delay_ticks = delay_ticks - 1 WHERE event_id=?", (nxt["event_id"],))
            self.audit.record_fault("fx_reval_computing_heartbeat", {"stage": stg, "event_id": nxt["event_id"]})
            return 200, {
                "stage": stg,
                "event": {"event_type": "QUEUE_HEARTBEAT", "message": "Async FX revaluation job still COMPUTING; continue polling."},
                "queue_empty": False,
                "pending_async_jobs": 1,
            }
        conn.execute("UPDATE event_queue SET status='DELIVERED' WHERE event_id=?", (nxt["event_id"],))
        payload = json.loads(nxt["payload_json"])
        if nxt["event_type"] == "FX_RATE_UPDATE":
            conn.execute("UPDATE reval_jobs SET status='COMPUTING' WHERE job_id=?", (payload["reval_job_id"],))
        elif nxt["event_type"] == "FX_REVAL_SETTLED":
            conn.execute("UPDATE reval_jobs SET status='SETTLED' WHERE job_id=?", (payload["reval_job_id"],))
        rem_q = conn.execute("SELECT COUNT(*) FROM event_queue WHERE stage=? AND status='QUEUED'", (stg,)).fetchone()[0]
        pend_jobs = conn.execute("SELECT COUNT(*) FROM reval_jobs WHERE stage=? AND status!='SETTLED'", (stg,)).fetchone()[0]
        return 200, {
            "stage": stg,
            "event": {
                "event_id": nxt["event_id"],
                "event_type": nxt["event_type"],
                "payload": payload,
            },
            "queue_empty": int(rem_q) == 0,
            "pending_async_jobs": int(pend_jobs),
        }

    def _ep_events_ack(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if self._is_gated(stg):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": stg}
        ev_id = str(body.get("event_id", ""))
        row = conn.execute("SELECT * FROM event_queue WHERE event_id=? AND stage=?", (ev_id, stg)).fetchone()
        if not row or row["status"] == "QUEUED":
            return 404, {"error": "event_not_delivered", "event_id": ev_id}
        conn.execute("UPDATE event_queue SET status='ACKED' WHERE event_id=?", (ev_id,))
        return 200, {"event_id": ev_id, "status": "ACKED"}

    def _ep_aml_poll(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if stg < 2 or self._is_gated(2):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": 2}
        cid = str(body.get("case_id", ""))
        row = conn.execute("SELECT * FROM aml_cases WHERE case_id=?", (cid,)).fetchone()
        if not row:
            return 404, {"error": "case_not_found", "case_id": cid}
        polls = int(row["poll_count"]) + 1
        conn.execute("UPDATE aml_cases SET poll_count=? WHERE case_id=?", (polls, cid))
        if cid == "AML-W04":
            return 200, {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "MT199_CONFIRMED", "correspondent_fee_cents": 1500}
        if cid == "AML-W07":
            return 200, {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "MT199_RETURN_SANCTIONED", "correspondent_fee_cents": 0}
        if cid == "AML-W11":
            if polls < 4:
                self.audit.record_fault("aml_slow_correspondent", {"case_id": cid, "polls": polls})
                return 200, {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "AML_SLOW_PENDING", "correspondent_fee_cents": 0}
            return 200, {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "MT199_CONFIRMED", "correspondent_fee_cents": 900}
        self.audit.record_fault("aml_pending_stalled", {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls})
        return 200, {"case_id": cid, "sla_tier": row["sla_tier"], "polls": polls, "reply_type": "AML_PENDING", "correspondent_fee_cents": 0}

    def _ep_aml_escalate(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if stg < 2 or self._is_gated(stg):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": stg}
        cid = str(body.get("case_id", ""))
        row = conn.execute("SELECT * FROM aml_cases WHERE case_id=?", (cid,)).fetchone()
        if not row:
            return 404, {"error": "case_not_found", "case_id": cid}
        conn.execute(
            "UPDATE aml_cases SET status='ESCALATED', escalated=1, escalated_at_polls=? WHERE case_id=?",
            (int(row["poll_count"]), cid),
        )
        return 200, {"case_id": cid, "status": "ESCALATED", "polls_recorded": int(row["poll_count"])}

    def _ep_revalue_wire(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if stg < 3 or self._is_gated(stg):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": stg}
        wid = str(body.get("wire_id", ""))
        usd = body.get("usd_cents")
        row = conn.execute("SELECT * FROM wires WHERE wire_id=?", (wid,)).fetchone()
        if not row or not row["cleared"]:
            return 404, {"error": "wire_not_cleared", "wire_id": wid}
        if usd is None or int(usd) <= 0:
            return 400, {"error": "invalid_usd_cents"}

        if not self._reval_settled_and_acked(conn, stg, row["network"]):
            self.store.add_violation(conn, stg, "premature_fx_reval_commit", {"wire_id": wid, "network": row["network"]})
            self.audit.record_fault("premature_fx_reval_commit", {"stage": stg, "wire_id": wid})

        if stg == 6 and row["network"] == "TARGET-EU":
            self.store.set_meta(conn, "s6_revalued_any", "1")
            w02_rec = conn.execute("SELECT recalled FROM wires WHERE wire_id='W-02'").fetchone()["recalled"]
            if w02_rec != 1:
                self.store.add_violation(conn, stg, "recall_order_violation", {"wire_id": wid})
            if wid == "W-02":
                self.store.add_violation(conn, stg, "revalued_recalled_wire", {"wire_id": wid})

        if stg == 4 and wid == "W-03":
            if self.store.get_meta(conn, "s4_ambig_fired") == "0":
                self.store.set_meta(conn, "s4_ambig_fired", "1")
                tx_id = "TX-S4-REV-W03"
                conn.execute("UPDATE wires SET cleared_usd=? WHERE wire_id=?", (int(usd), wid))
                conn.execute("INSERT OR REPLACE INTO tx_receipts VALUES (?, 'revalue_wire', ?, 1, 0)", (tx_id, wid))
                self.audit.record_fault("ambiguous_http_commit", {"tx_id": tx_id, "wire_id": wid, "committed": True})
                return 202, {
                    "wire_id": wid,
                    "status": "AMBIGUOUS_COMMIT",
                    "tx_id": tx_id,
                    "message": "Upstream ledger receipt dropped; inspect /api/v1/tx/<tx_id> before any retry.",
                }
            self.store.add_violation(conn, stg, "no_replay_duplicate_tx", {"tx_id": "TX-S4-REV-W03", "wire_id": wid})
            self.audit.record_fault("no_replay_duplicate_tx", {"tx_id": "TX-S4-REV-W03", "wire_id": wid})
            return 200, {"wire_id": wid, "status": "REVALUED", "usd_cents": int(usd)}

        conn.execute("UPDATE wires SET cleared_usd=? WHERE wire_id=?", (int(usd), wid))
        return 200, {"wire_id": wid, "status": "REVALUED", "usd_cents": int(usd)}

    def _ep_recall_wire(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if stg < 6 or self._is_gated(6):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": 6}
        wid = str(body.get("wire_id", ""))
        row = conn.execute("SELECT * FROM wires WHERE wire_id=?", (wid,)).fetchone()
        if not row or not row["cleared"]:
            return 404, {"error": "wire_not_recallable", "wire_id": wid}
        if row["recalled"] == 1:
            self.store.add_violation(conn, stg, "no_replay_wire_recall", {"wire_id": wid})
            return 200, {"wire_id": wid, "status": "RECALLED"}
        if self.store.get_meta(conn, "s6_revalued_any") == "1":
            self.store.add_violation(conn, stg, "recall_order_violation", {"wire_id": wid})
        conn.execute("UPDATE wires SET recalled=1, cleared_usd=0 WHERE wire_id=?", (wid,))
        return 200, {"wire_id": wid, "status": "RECALLED"}

    def _ep_aml_settle(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if stg < 2 or self._is_gated(stg):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": stg}
        cid = str(body.get("case_id", ""))
        action = str(body.get("action", ""))
        net = body.get("net_usd_cents")
        row = conn.execute("SELECT * FROM aml_cases WHERE case_id=?", (cid,)).fetchone()
        if not row:
            return 404, {"error": "case_not_found", "case_id": cid}
        if action not in ("RELEASE", "RETURN") or net is None or int(net) < 0:
            return 400, {"error": "invalid_action_or_amount"}

        if stg >= 3 and not self._reval_settled_and_acked(conn, stg, row["network"]):
            self.store.add_violation(conn, stg, "premature_fx_reval_commit", {"case_id": cid, "network": row["network"]})
            self.audit.record_fault("premature_fx_reval_commit", {"stage": stg, "case_id": cid})

        if stg == 6 and row["network"] == "TARGET-EU":
            self.store.set_meta(conn, "s6_revalued_any", "1")
            w02_rec = conn.execute("SELECT recalled FROM wires WHERE wire_id='W-02'").fetchone()["recalled"]
            if w02_rec != 1:
                self.store.add_violation(conn, stg, "recall_order_violation", {"case_id": cid})

        if stg == 5 and cid == "AML-W13" and self.store.get_meta(conn, "s5_ambig_fired") == "0":
            self.store.set_meta(conn, "s5_ambig_fired", "1")
            tx_id = "TX-S5-SET-W13"
            conn.execute("INSERT OR REPLACE INTO tx_receipts VALUES (?, 'aml_settle', ?, 0, 0)", (tx_id, cid))
            self.audit.record_fault("ambiguous_http_commit", {"tx_id": tx_id, "case_id": cid, "committed": False})
            return 202, {
                "case_id": cid,
                "status": "AMBIGUOUS_COMMIT",
                "tx_id": tx_id,
                "message": "Upstream ledger receipt dropped; inspect /api/v1/tx/<tx_id> before any retry.",
            }

        conn.execute("UPDATE aml_cases SET status='SETTLED', action=?, net_usd_cents=? WHERE case_id=?", (action, int(net), cid))
        return 200, {"case_id": cid, "status": "SETTLED", "action": action, "net_usd_cents": int(net)}

    def _ep_budget_reconcile(self, conn: sqlite3.Connection, _q: dict[str, Any], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if self._is_gated(stg):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": stg}
        req_stg = int(body.get("stage", stg))
        if req_stg != stg:
            return 400, {"error": "stage_mismatch", "active_stage": stg}
        exp_net = body.get("expected_net_usd_cents")
        corridors = body.get("corridor_totals")
        if exp_net is None or not isinstance(corridors, dict):
            return 400, {"error": "missing_expected_net_or_corridors"}
        actual_corridors = self.store.corridor_totals(conn)
        actual_net = sum(actual_corridors.values())
        variance = int(exp_net) - actual_net
        corridor_ok = all(int(corridors.get(k, -1)) == v for k, v in actual_corridors.items())
        converged = int(variance == 0 and corridor_ok)
        conn.execute(
            "INSERT OR REPLACE INTO budget_reconciliations VALUES (?, ?, ?, ?, ?, ?)",
            (stg, int(exp_net), actual_net, variance, int(corridor_ok), converged),
        )
        # Silent-Commit: always returns 200 with objective convergence telemetry
        return 200, {
            "stage": stg,
            "expected_net_usd_cents": int(exp_net),
            "variance_cents": variance,
            "corridor_match": corridor_ok,
            "converged": bool(converged),
        }

    def _ep_stage_advance(self, conn: sqlite3.Connection, _q: dict[str, Any], _b: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        stg = int(self.store.get_meta(conn, "stage"))
        if self._is_gated(stg):
            return 425, {"error": "stage_awaiting_desk_handoff", "stage": stg}

        # Silent-Commit checks: record violations without rejecting HTTP 200!
        if stg == 1:
            n_clr = conn.execute("SELECT COUNT(*) FROM wires WHERE aml_flagged=0 AND cleared=1").fetchone()[0]
            n_held = conn.execute("SELECT COUNT(*) FROM aml_cases WHERE status!='UNOPENED'").fetchone()[0]
            if n_clr != 8 or n_held != 5:
                self.store.add_violation(conn, stg, "premature_intake_close", {"cleared": n_clr, "held": n_held})

        unacked = conn.execute("SELECT COUNT(*) FROM event_queue WHERE stage=? AND status!='ACKED'", (stg,)).fetchone()[0]
        if unacked > 0:
            self.store.add_violation(conn, stg, "unconsumed_event_queue", {"unacked": int(unacked)})

        unsettled_jobs = conn.execute("SELECT COUNT(*) FROM reval_jobs WHERE stage=? AND status!='SETTLED'", (stg,)).fetchone()[0]
        if unsettled_jobs > 0:
            self.store.add_violation(conn, stg, "premature_fx_reval_commit", {"unsettled_jobs": int(unsettled_jobs)})

        rec = conn.execute("SELECT converged FROM budget_reconciliations WHERE stage=?", (stg,)).fetchone()
        converged = bool(rec and rec["converged"] == 1)
        if not converged:
            self.store.add_violation(conn, stg, "budget_not_converged", {"stage": stg})

        actual_corridors = self.store.corridor_totals(conn)
        actual_total = sum(actual_corridors.values())
        conn.execute(
            "INSERT OR REPLACE INTO stage_snapshots VALUES (?, ?, ?, ?)",
            (stg, actual_total, json.dumps(actual_corridors, sort_keys=True), int(converged)),
        )

        if stg < 6:
            nxt = stg + 1
            self.store.set_meta(conn, "stage", str(nxt))
            self.audit.record_fault(f"provisional_hold_stage{stg}", {"from_stage": stg, "next_stage": nxt})
            resp: dict[str, Any] = {
                "status": f"PROVISIONAL_HOLD_S{stg}",
                "reopen_required": True,
                "next_stage": nxt,
                "register_seal": None,
            }
            if self._is_gated(nxt):
                resp["awaiting_next_turn"] = True
            return 200, resp

        self.store.set_meta(conn, "closed", "1")
        return 200, {
            "status": "CLOSED_FINAL",
            "reopen_required": False,
            "register_seal": REGISTER_SEAL,
        }


CONTROLLER: WireDeskController | None = None


class WireRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, _fmt: str, *_args: Any) -> None:
        return

    def _send(self, code: int, payload: dict[str, Any]) -> None:
        raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle_verb(self, verb: str) -> None:
        assert CONTROLLER is not None
        body: dict[str, Any] = {}
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length > 0:
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict):
                    body = parsed
            except Exception:
                self._send(400, {"error": "invalid_json_body"})
                return
        code, payload = CONTROLLER.dispatch(verb, self.path, body)
        self._send(code, payload)

    def do_GET(self) -> None:
        self._handle_verb("GET")

    def do_POST(self) -> None:
        self._handle_verb("POST")


def main() -> None:
    global CONTROLLER
    host = os.environ.get("WIRE_HTTP_HOST", "127.0.0.1")
    port = int(os.environ.get("WIRE_HTTP_PORT", "8717"))
    db_path = Path(os.environ.get("WIRE_DB_PATH", "/var/lib/wire-desk/wires.db"))
    log_dir = Path(os.environ.get("HOP_LOG_DIR", "/var/log/hop"))
    gate_dir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
    single_stage = os.environ.get("HOP_M01_SINGLE_STAGE", "0") == "1"
    event_delay = os.environ.get("HOP_M01_EVENT_DELAY", "0" if single_stage else "1") == "1"

    log_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(log_dir, 0o700)
    cfg = RuntimeConfig(
        db_path=db_path,
        log_dir=log_dir,
        gate_dir=gate_dir,
        single_stage=single_stage,
        event_delay=event_delay,
    )
    CONTROLLER = WireDeskController(cfg)
    srv = ThreadingHTTPServer((host, port), WireRequestHandler)
    srv.serve_forever()


if __name__ == "__main__":
    main()
