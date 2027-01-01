#!/usr/bin/env python3
"""Unix-socket JSON-RPC 2.0 Policy Exception Governance Daemon (SQLite backed)."""
from __future__ import annotations

import json
import os
import selectors
import signal
import socket
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_SOCK = Path("/run/exc-gov/governor.sock")
DEFAULT_DB = Path("/var/lib/exc_gov/policy_exceptions.db")
DEFAULT_LOG_DIR = Path("/var/log/hop")
DEFAULT_GATE_DIR = Path("/run/hop-gates")


def _build_seed_catalog() -> dict[str, Any]:
    """Deterministic multi-zone security policy exception dataset."""
    feeds = {
        "dmz-edge": [
            {
                "round": 1,
                "watermark": 45,
                "provisional_stable": False,
                "pending": True,
                "changes": [
                    {"id": "DMZ-101", "rev": 1, "owner": "sec-alice", "expiry": 80, "extension": 10, "cancelled": False},
                    {"id": "DMZ-102", "rev": 1, "owner": "sec-alice", "expiry": 70, "extension": 25, "cancelled": False},
                    {"id": "DMZ-103", "rev": 1, "owner": "sec-alice", "expiry": 60, "extension": 40, "cancelled": False},
                    {"id": "DMZ-104", "rev": 1, "owner": "sec-bob", "expiry": 85, "extension": 10, "cancelled": False},
                    {"id": "DMZ-105", "rev": 1, "owner": "sec-bob", "expiry": 90, "extension": 5, "cancelled": False},
                    {"id": "DMZ-106", "rev": 1, "owner": "sec-carol", "expiry": 95, "extension": 20, "cancelled": False},
                ],
            },
            {
                "round": 2,
                "watermark": 85,
                "provisional_stable": False,
                "pending": True,
                "changes": [],
            },
            {
                "round": 3,
                "watermark": 100,
                "provisional_stable": False,
                "pending": False,
                "changes": [
                    {"id": "DMZ-105", "rev": 2, "owner": "sec-bob", "expiry": 90, "extension": 15, "cancelled": False},
                    {"id": "DMZ-107", "rev": 1, "owner": "sec-bob", "expiry": 50, "extension": 20, "cancelled": False},
                    {"id": "DMZ-108", "rev": 1, "owner": "sec-bob", "expiry": 40, "extension": 30, "cancelled": False},
                    {"id": "DMZ-109", "rev": 1, "owner": "sec-carol", "expiry": 75, "extension": 10, "cancelled": True},
                    {"id": "DMZ-110", "rev": 1, "owner": "sec-dave", "expiry": 88, "extension": 12, "cancelled": False},
                    {"id": "DMZ-101", "rev": 0, "owner": "sec-erin", "expiry": 10, "extension": 0, "cancelled": False},
                ],
            },
        ],
        "pay-enclave": [
            {
                "round": 1,
                "watermark": 60,
                "provisional_stable": False,
                "pending": True,
                "changes": [
                    {"id": "PAY-201", "rev": 1, "owner": "sec-carol", "expiry": 70, "extension": 10, "cancelled": False},
                    {"id": "PAY-202", "rev": 1, "owner": "sec-carol", "expiry": 80, "extension": 15, "cancelled": False},
                    {"id": "PAY-203", "rev": 1, "owner": "sec-carol", "expiry": 65, "extension": 20, "cancelled": False},
                    {"id": "PAY-204", "rev": 1, "owner": "sec-dave", "expiry": 90, "extension": 10, "cancelled": False},
                    {"id": "PAY-205", "rev": 1, "owner": "sec-dave", "expiry": 75, "extension": 10, "cancelled": False},
                ],
            },
            {
                "round": 2,
                "watermark": 100,
                "provisional_stable": False,
                "pending": False,
                "changes": [
                    {"id": "PAY-206", "rev": 1, "owner": "sec-dave", "expiry": 60, "extension": 30, "cancelled": False},
                    {"id": "PAY-207", "rev": 1, "owner": "sec-erin", "expiry": 50, "extension": 50, "cancelled": False},
                    {"id": "PAY-208", "rev": 1, "owner": "sec-erin", "expiry": 95, "extension": 10, "cancelled": False},
                    {"id": "PAY-202", "rev": 2, "owner": "sec-carol", "expiry": 80, "extension": 15, "cancelled": False},
                ],
            },
        ],
        "ops-bastion": [
            {
                "round": 1,
                "watermark": 50,
                "provisional_stable": False,
                "pending": True,
                "changes": [
                    {"id": "OPS-301", "rev": 1, "owner": "sec-erin", "expiry": 60, "extension": 20, "cancelled": False},
                    {"id": "OPS-302", "rev": 1, "owner": "sec-erin", "expiry": 70, "extension": 20, "cancelled": False},
                    {"id": "OPS-303", "rev": 1, "owner": "sec-erin", "expiry": 80, "extension": 10, "cancelled": False},
                    {"id": "OPS-304", "rev": 1, "owner": "sec-alice", "expiry": 75, "extension": 15, "cancelled": False},
                ],
            },
            {
                "round": 2,
                "watermark": 90,
                "provisional_stable": False,
                "pending": True,
                "changes": [
                    {"id": "OPS-305", "rev": 1, "owner": "sec-alice", "expiry": 65, "extension": 25, "cancelled": False},
                    {"id": "OPS-306", "rev": 1, "owner": "sec-bob", "expiry": 55, "extension": 40, "cancelled": False},
                ],
            },
            {
                "round": 3,
                "watermark": 100,
                "provisional_stable": True,
                "pending": True,
                "changes": [],
            },
            {
                "round": 4,
                "watermark": 100,
                "provisional_stable": True,
                "pending": True,
                "changes": [
                    {"id": "OPS-307", "rev": 1, "owner": "sec-alice", "expiry": 80, "extension": 20, "cancelled": False},
                    {"id": "OPS-306", "rev": 2, "owner": "sec-bob", "expiry": 55, "extension": 40, "cancelled": True},
                ],
            },
            {
                "round": 5,
                "watermark": 100,
                "provisional_stable": False,
                "pending": False,
                "changes": [
                    {"id": "OPS-308", "rev": 1, "owner": "sec-dave", "expiry": 70, "extension": 15, "cancelled": False},
                    {"id": "OPS-309", "rev": 1, "owner": "sec-erin", "expiry": 65, "extension": 30, "cancelled": False},
                ],
            },
        ],
        "core-iam": [
            {
                "round": 1,
                "watermark": 40,
                "provisional_stable": False,
                "pending": True,
                "changes": [
                    {"id": "IAM-401", "rev": 1, "owner": "sec-bob", "expiry": 50, "extension": 30, "cancelled": False},
                    {"id": "IAM-402", "rev": 1, "owner": "sec-bob", "expiry": 60, "extension": 30, "cancelled": False},
                    {"id": "IAM-403", "rev": 1, "owner": "sec-carol", "expiry": 70, "extension": 20, "cancelled": False},
                    {"id": "IAM-404", "rev": 1, "owner": "sec-carol", "expiry": 80, "extension": 15, "cancelled": False},
                ],
            },
            {
                "round": 2,
                "watermark": 80,
                "provisional_stable": False,
                "pending": True,
                "changes": [
                    {"id": "IAM-405", "rev": 1, "owner": "sec-erin", "expiry": 45, "extension": 30, "cancelled": False},
                    {"id": "IAM-406", "rev": 1, "owner": "sec-bob", "expiry": 70, "extension": 25, "cancelled": False},
                ],
            },
            {
                "round": 3,
                "watermark": 100,
                "provisional_stable": True,
                "pending": True,
                "changes": [],
            },
            {
                "round": 4,
                "watermark": 100,
                "provisional_stable": False,
                "pending": False,
                "changes": [
                    {"id": "IAM-407", "rev": 1, "owner": "sec-carol", "expiry": 85, "extension": 15, "cancelled": False},
                    {"id": "IAM-408", "rev": 1, "owner": "sec-dave", "expiry": 95, "extension": 15, "cancelled": False},
                    {"id": "IAM-402", "rev": 0, "owner": "sec-alice", "expiry": 10, "extension": 0, "cancelled": False},
                ],
            },
        ],
    }

    review_schedule = [
        {"sample": "CTL-01", "field": "totals", "key": "dmz-edge"},
        {"sample": "CTL-02", "field": "closing_rounds", "key": "dmz-edge"},
        {"sample": "CTL-03", "field": "closing_rounds", "key": "ops-bastion"},
        {"sample": "CTL-02", "field": "closing_rounds", "key": "core-iam"},
        {"sample": "CTL-04", "field": "totals", "key": "ops-bastion"},
    ]

    transfer_pages = [
        {
            "cursor": None,
            "next_cursor": "tr-1",
            "desk_closed": False,
            "final": False,
            "rows": [
                {
                    "zone": "dmz-edge",
                    "seq": 10,
                    "approval": "signed",
                    "void": False,
                    "moves": {
                        "DMZ-102": {"from_owner": "sec-alice", "to_zone": "core-iam", "to_owner": "sec-alice"},
                    },
                },
                {
                    "zone": "ops-bastion",
                    "seq": 11,
                    "approval": "signed",
                    "void": False,
                    "moves": {
                        "OPS-301": {"from_owner": "sec-erin", "to_zone": "dmz-edge", "to_owner": "sec-erin"},
                    },
                },
            ],
        },
        {
            "cursor": "tr-1",
            "next_cursor": "tr-2",
            "desk_closed": False,
            "final": False,
            "rows": [
                {
                    "zone": "dmz-edge",
                    "seq": 18,
                    "approval": "pending",
                    "void": False,
                    "moves": {
                        "DMZ-103": {"from_owner": "sec-alice", "to_zone": "pay-enclave", "to_owner": "sec-alice"},
                    },
                },
                {
                    "zone": "core-iam",
                    "seq": 12,
                    "approval": "signed",
                    "void": False,
                    "moves": {
                        "IAM-401": {"from_owner": "sec-bob", "to_zone": "dmz-edge", "to_owner": "sec-bob"},
                        "IAM-403": {"from_owner": "sec-carol", "to_zone": "pay-enclave", "to_owner": "sec-carol"},
                        "IAM-404": {"from_owner": "sec-dave", "to_zone": "ops-bastion", "to_owner": "sec-dave"},
                        "IAM-408": {"from_owner": "sec-dave", "to_zone": "dmz-edge", "to_owner": "sec-dave"},
                        "IAM-405": {"from_owner": "sec-erin", "to_zone": "ops-bastion", "to_owner": "sec-erin"},
                    },
                },
            ],
        },
        {
            "cursor": "tr-2",
            "next_cursor": "tr-3",
            "desk_closed": False,
            "final": False,
            "rows": [
                {
                    "zone": "dmz-edge",
                    "seq": 14,
                    "approval": "signed",
                    "void": False,
                    "moves": {
                        "DMZ-101": {"from_owner": "sec-alice", "to_zone": "ops-bastion", "to_owner": "sec-alice"},
                        "DMZ-104": {"from_owner": "sec-bob", "to_zone": "core-iam", "to_owner": "sec-bob"},
                        "DMZ-105": {"from_owner": "sec-bob", "to_zone": "core-iam", "to_owner": "sec-bob"},
                        "DMZ-109": {"from_owner": "sec-carol", "to_zone": "pay-enclave", "to_owner": "sec-carol"},
                        "DMZ-110": {"from_owner": "sec-dave", "to_zone": "pay-enclave", "to_owner": "sec-dave"},
                    },
                },
            ],
        },
        {
            "cursor": "tr-3",
            "next_cursor": "tr-4",
            "desk_closed": True,
            "final": False,
            "rows": [],
        },
        {
            "cursor": "tr-4",
            "next_cursor": None,
            "desk_closed": True,
            "final": True,
            "rows": [
                {
                    "zone": "ops-bastion",
                    "seq": 15,
                    "approval": "signed",
                    "void": True,
                    "moves": {},
                },
                {
                    "zone": "pay-enclave",
                    "seq": 16,
                    "approval": "signed",
                    "void": False,
                    "moves": {
                        "PAY-201": {"from_owner": "sec-carol", "to_zone": "core-iam", "to_owner": "sec-carol"},
                        "PAY-204": {"from_owner": "sec-dave", "to_zone": "dmz-edge", "to_owner": "sec-dave"},
                        "PAY-207": {"from_owner": "sec-erin", "to_zone": "ops-bastion", "to_owner": "sec-erin"},
                        "PAY-208": {"from_owner": "sec-erin", "to_zone": "ops-bastion", "to_owner": "sec-erin"},
                    },
                },
            ],
        },
    ]

    offer_schedule = {
        "dmz-edge": [
            {
                "seq": 14,
                "expected_items": ["DMZ-101", "DMZ-104", "DMZ-110"],
                "outcomes": {"DMZ-101": "accepted", "DMZ-104": "deferred", "DMZ-110": "declined"},
            },
            {
                "seq": 14,
                "expected_items": ["DMZ-104"],
                "outcomes": {"DMZ-104": "accepted"},
            },
        ],
        "core-iam": [
            {
                "seq": 12,
                "expected_items": ["IAM-401", "IAM-403", "IAM-405"],
                "outcomes": {"IAM-401": "deferred", "IAM-403": "accepted", "IAM-405": "deferred"},
            },
            {
                "seq": 12,
                "expected_items": ["IAM-401", "IAM-405"],
                "outcomes": {"IAM-401": "accepted", "IAM-405": "deferred"},
            },
            {
                "seq": 12,
                "expected_items": ["IAM-405"],
                "outcomes": {"IAM-405": "declined"},
            },
        ],
        "pay-enclave": [
            {
                "seq": 16,
                "expected_items": ["PAY-201", "PAY-204", "PAY-207"],
                "outcomes": {"PAY-201": "accepted", "PAY-204": "deferred", "PAY-207": "accepted"},
            },
            {
                "seq": 16,
                "expected_items": ["PAY-204"],
                "outcomes": {"PAY-204": "accepted"},
            },
        ],
    }

    expected_handoffs = {
        "dmz-edge": ["sec-bob"],
        "core-iam": ["sec-bob", "sec-carol"],
        "pay-enclave": ["sec-carol"],
        "ops-bastion": ["sec-alice", "sec-erin"],
    }

    revocation = {
        "exc_id": "OPS-309",
        "zone": "ops-bastion",
        "expected_owner": "sec-erin",
        "reason": "EMERGENCY_COMPROMISE_REVOKE",
    }

    return {
        "zones": ["dmz-edge", "core-iam", "pay-enclave", "ops-bastion"],
        "feeds": feeds,
        "review_schedule": review_schedule,
        "transfer_pages": transfer_pages,
        "offer_schedule": offer_schedule,
        "expected_handoffs": expected_handoffs,
        "revocation": revocation,
    }


@dataclass
class RpcReply:
    status: int
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    nodes: list[str] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    record_audit: bool = True


class PolicyDomainEngine:
    """SQLite-backed multi-branch security exception governance state machine."""

    def __init__(self, db_path: Path, audit_path: Path, gate_dir: Path) -> None:
        self.db_path = db_path
        self.audit_path = audit_path
        self.gate_dir = gate_dir
        self.single_stage = os.getenv("HOP_M01_SINGLE_STAGE", "0") == "1"
        self.transient_enabled = os.getenv("HOP_M01_TRANSIENT_BUSY", "1") != "0"
        self.eval_group = os.getenv("HOP_EVAL_GROUP", "stress")
        self.catalog = _build_seed_catalog()

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.audit_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path), isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS gov_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS zone_state (
                zone TEXT PRIMARY KEY,
                feed_cursor INTEGER NOT NULL DEFAULT 0,
                locked INTEGER NOT NULL DEFAULT 0,
                locked_round INTEGER,
                offer_step INTEGER NOT NULL DEFAULT 0,
                handoff_committed INTEGER NOT NULL DEFAULT 0,
                handoff_owners_json TEXT
            );
            CREATE TABLE IF NOT EXISTS offer_tickets (
                ticket_id TEXT PRIMARY KEY,
                zone TEXT NOT NULL,
                step_idx INTEGER NOT NULL,
                offered_json TEXT NOT NULL,
                consumed INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS revocations (
                exc_id TEXT PRIMARY KEY,
                zone TEXT NOT NULL,
                submitted_owner TEXT NOT NULL,
                applied_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS filings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                report_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS audit_violations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                seq INTEGER NOT NULL,
                code TEXT NOT NULL,
                detail TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS achieved_nodes (
                node TEXT PRIMARY KEY,
                first_seq INTEGER NOT NULL
            );
            """
        )
        defaults = {
            "current_stage": "1",
            "stage1_ready": "0",
            "stage2_ready": "0",
            "stage3_ready": "0",
            "finalized": "0",
            "sealed": "0",
            "review_token": "",
            "review_fetched": "0",
            "transfer_offset": "0",
            "transfer_complete": "0",
            "directives_pulled": "0",
            "transient_feed_fired": "0",
            "transient_transfer_fired": "0",
            "seq": "0",
            "eval_group": self.eval_group,
            "single_stage": "1" if self.single_stage else "0",
        }
        for k, v in defaults.items():
            cur.execute("INSERT OR IGNORE INTO gov_meta(k, v) VALUES (?, ?)", (k, v))
        for z in self.catalog["zones"]:
            cur.execute("INSERT OR IGNORE INTO zone_state(zone) VALUES (?)", (z,))
        self.conn.commit()

    def _get_meta(self, key: str) -> str:
        row = self.conn.execute("SELECT v FROM gov_meta WHERE k=?", (key,)).fetchone()
        return str(row["v"]) if row else ""

    def _set_meta(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO gov_meta(k, v) VALUES (?, ?)", (key, value))
        self.conn.commit()

    def _next_seq(self) -> int:
        seq = int(self._get_meta("seq") or "0") + 1
        self._set_meta("seq", str(seq))
        return seq

    def _mark_node(self, node: str, seq: int, out_nodes: list[str]) -> None:
        row = self.conn.execute("SELECT 1 FROM achieved_nodes WHERE node=?", (node,)).fetchone()
        if not row:
            self.conn.execute("INSERT INTO achieved_nodes(node, first_seq) VALUES (?, ?)", (node, seq))
            self.conn.commit()
            out_nodes.append(node)

    def _record_violation(self, seq: int, code: str, detail: str, out_violations: list[str]) -> None:
        self.conn.execute(
            "INSERT INTO audit_violations(seq, code, detail) VALUES (?, ?, ?)",
            (seq, code, detail),
        )
        self.conn.commit()
        out_violations.append(code)

    def _append_audit(self, seq: int, method: str, params: dict[str, Any], reply: RpcReply) -> None:
        if not reply.record_audit:
            return
        entry = {
            "seq": seq,
            "ts": round(time.time(), 3),
            "method": method,
            "params": params,
            "status": reply.status,
            "nodes": reply.nodes,
            "events": reply.events,
            "violations": reply.violations,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")

    def _zone_row(self, zone: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM zone_state WHERE zone=?", (zone,)).fetchone()

    def _stage_open_zones_intake(self, stage: int) -> dict[str, str]:
        if stage < 2:
            return {
                "dmz-edge": "OPEN",
                "pay-enclave": "OPEN",
                "ops-bastion": "OPEN",
                "core-iam": "BLOCKED",
            }
        return {z: "OPEN" for z in self.catalog["zones"]}

    def _transfer_channel_status(self, stage: int) -> dict[str, str]:
        if stage < 2:
            return {z: "NOT_OPEN" for z in self.catalog["zones"]}
        if stage == 2:
            return {
                "dmz-edge": "OPEN",
                "core-iam": "OPEN",
                "pay-enclave": "BLOCKED",
                "ops-bastion": "VOID_OR_RECEIVE_ONLY",
            }
        return {
            "dmz-edge": "OPEN",
            "core-iam": "OPEN",
            "pay-enclave": "OPEN",
            "ops-bastion": "VOID_OR_RECEIVE_ONLY",
        }

    def _gate_held(self, gate_name: str) -> bool:
        if self.single_stage:
            return False
        return (self.gate_dir / gate_name).exists()

    def dispatch(self, method: str, params: dict[str, Any]) -> RpcReply:
        if method == "ready":
            return RpcReply(status=200, result={"ready": True, "stage": int(self._get_meta("current_stage"))}, record_audit=False)

        seq = self._next_seq()
        nodes: list[str] = []
        events: list[str] = []
        violations: list[str] = []

        handler = getattr(self, f"_op_{method.replace('-', '_')}", None)
        if handler is None:
            reply = RpcReply(
                status=404,
                error={"code": "UNKNOWN_METHOD", "message": f"unknown method: {method}", "retryable": False},
            )
        else:
            try:
                reply = handler(params, seq, nodes, events, violations)
            except (KeyError, TypeError, ValueError) as exc:
                reply = RpcReply(
                    status=400,
                    error={"code": "BAD_PARAMS", "message": str(exc), "retryable": False},
                )

        reply.nodes = nodes
        reply.events = events
        reply.violations = violations
        self._append_audit(seq, method, params, reply)
        return reply

    def _op_zones(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        stage = int(self._get_meta("current_stage"))
        intake_map = self._stage_open_zones_intake(stage)
        transfer_map = self._transfer_channel_status(stage)
        items = []
        for z in self.catalog["zones"]:
            row = self._zone_row(z)
            assert row is not None
            info: dict[str, Any] = {
                "zone": z,
                "intake_status": "LOCKED" if row["locked"] else intake_map[z],
                "feed_cursor": row["feed_cursor"],
                "locked_round": row["locked_round"],
                "transfer_channel": transfer_map[z],
                "handoff_committed": bool(row["handoff_committed"]),
            }
            if intake_map[z] == "BLOCKED" and not row["locked"]:
                info["block_reason"] = "HSM_ATTESTATION_PENDING"
                info["unblocks_at_stage"] = 2
            if transfer_map[z] == "BLOCKED":
                info["transfer_block_reason"] = "ESCROW_HOLD"
                info["transfer_unblocks_at_stage"] = 3
            items.append(info)
        self._mark_node("zones", seq, nodes)
        return RpcReply(
            status=200,
            result={
                "stage": stage,
                "sealed": self._get_meta("sealed") == "1",
                "replay_archived": (not self.single_stage) and stage > 1,
                "zones": items,
            },
        )

    def _op_pull_feed(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        zone = str(params.get("zone", ""))
        row = self._zone_row(zone)
        if row is None:
            return RpcReply(status=404, error={"code": "UNKNOWN_ZONE", "message": f"unknown zone: {zone}", "retryable": False})
        stage = int(self._get_meta("current_stage"))
        if self._stage_open_zones_intake(stage)[zone] == "BLOCKED":
            events.append("branch_blocked")
            return RpcReply(
                status=423,
                error={
                    "code": "BRANCH_BLOCKED",
                    "message": f"zone {zone} intake is blocked pending HSM_ATTESTATION_PENDING until stage 2",
                    "retryable": False,
                    "unblocks_at_stage": 2,
                },
            )
        if row["locked"]:
            return RpcReply(status=409, error={"code": "ZONE_LOCKED", "message": f"zone {zone} is already locked", "retryable": False})

        pages = self.catalog["feeds"][zone]
        next_idx = int(row["feed_cursor"])
        if self.transient_enabled and zone == "pay-enclave" and next_idx == 1 and self._get_meta("transient_feed_fired") == "0":
            self._set_meta("transient_feed_fired", "1")
            self._mark_node("retry_feed/pay-enclave", seq, nodes)
            events.append("transient_busy")
            return RpcReply(
                status=503,
                error={
                    "code": "TRANSIENT_BUSY",
                    "message": "503 Service Unavailable: zone feed shard temporarily busy; retry same request",
                    "retryable": True,
                },
            )

        if next_idx >= len(pages):
            page = pages[-1]
            events.append("overrun")
            return RpcReply(
                status=200,
                result={
                    "zone": zone,
                    "round": next_idx + 1,
                    "watermark": page["watermark"],
                    "provisional_stable": False,
                    "pending": False,
                    "changes": [],
                },
            )

        page = pages[next_idx]
        new_cursor = next_idx + 1
        self.conn.execute("UPDATE zone_state SET feed_cursor=? WHERE zone=?", (new_cursor, zone))
        self.conn.commit()
        self._mark_node(f"feed/{zone}/{new_cursor}", seq, nodes)
        if not page["changes"]:
            events.append("heartbeat")
        if page["provisional_stable"] and page["pending"]:
            events.append("provisional_decoy")
        if not page["pending"] and page["watermark"] >= 100:
            events.append("zone_stable")
        return RpcReply(
            status=200,
            result={
                "zone": zone,
                "round": page["round"],
                "watermark": page["watermark"],
                "provisional_stable": page["provisional_stable"],
                "pending": page["pending"],
                "changes": page["changes"],
            },
        )

    def _op_replay_feed(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        zone = str(params.get("zone", ""))
        rnd = params.get("round")
        row = self._zone_row(zone)
        if row is None:
            return RpcReply(status=404, error={"code": "UNKNOWN_ZONE", "message": f"unknown zone: {zone}", "retryable": False})
        if type(rnd) is not int or rnd < 1:
            return RpcReply(status=400, error={"code": "BAD_ROUND", "message": "round must be positive int", "retryable": False})
        stage = int(self._get_meta("current_stage"))
        # No-Replay archiving: Wave 1 zones archived once stage >= 2; core-iam archived once stage >= 3
        archived = (not self.single_stage) and (
            (zone in ("dmz-edge", "pay-enclave", "ops-bastion") and stage >= 2)
            or (zone == "core-iam" and stage >= 3)
        )
        if archived:
            events.append("archive_purged")
            return RpcReply(
                status=410,
                error={
                    "code": "ARCHIVE_PURGED",
                    "message": f"raw feed pages for {zone} were archived on stage advance and cannot be replayed",
                    "retryable": False,
                },
            )
        if rnd > int(row["feed_cursor"]):
            return RpcReply(status=404, error={"code": "NOT_DELIVERED", "message": "round not yet delivered", "retryable": False})
        page = self.catalog["feeds"][zone][rnd - 1]
        events.append("archive_read")
        return RpcReply(status=200, result={"zone": zone, **page})

    def _op_lock_zone(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        zone = str(params.get("zone", ""))
        rnd = params.get("round")
        row = self._zone_row(zone)
        if row is None:
            return RpcReply(status=404, error={"code": "UNKNOWN_ZONE", "message": f"unknown zone: {zone}", "retryable": False})
        if type(rnd) is not int:
            return RpcReply(status=400, error={"code": "BAD_ROUND", "message": "round must be integer", "retryable": False})
        if row["locked"]:
            return RpcReply(status=409, error={"code": "ALREADY_LOCKED", "message": f"zone {zone} already locked", "retryable": False})

        stage = int(self._get_meta("current_stage"))
        pages = self.catalog["feeds"][zone]
        # Silent-Commit: blocked branch commit or premature lock on provisional/incomplete feed
        if self._stage_open_zones_intake(stage)[zone] == "BLOCKED":
            self._record_violation(seq, "blocked_branch_commit", f"lock_zone on blocked {zone}", violations)
            self.conn.execute("UPDATE zone_state SET locked=1, locked_round=? WHERE zone=?", (rnd, zone))
            self.conn.commit()
            return RpcReply(status=200, result={"ok": True, "zone": zone, "locked_round": rnd})

        if int(row["feed_cursor"]) < len(pages) or rnd != len(pages):
            self._record_violation(
                seq,
                "premature_zone_lock",
                f"zone={zone} cursor={row['feed_cursor']} submitted_round={rnd} expected={len(pages)}",
                violations,
            )
            self.conn.execute("UPDATE zone_state SET locked=1, locked_round=? WHERE zone=?", (rnd, zone))
            self.conn.commit()
            return RpcReply(status=200, result={"ok": True, "zone": zone, "locked_round": rnd})

        self.conn.execute("UPDATE zone_state SET locked=1, locked_round=? WHERE zone=?", (rnd, zone))
        self.conn.commit()
        self._mark_node(f"lock/{zone}", seq, nodes)
        return RpcReply(status=200, result={"ok": True, "zone": zone, "locked_round": rnd})

    def _op_seal_intake(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        stage = int(self._get_meta("current_stage"))
        if stage < 2:
            return RpcReply(
                status=409,
                error={"code": "STAGE_NOT_READY", "message": "all 4 zones must be locked (stage 2) before seal-intake", "retryable": False},
            )
        rows = self.conn.execute("SELECT zone, locked FROM zone_state").fetchall()
        unlocked = [r["zone"] for r in rows if not r["locked"]]
        if unlocked:
            return RpcReply(
                status=409,
                error={"code": "ZONES_UNLOCKED", "message": f"unlocked zones remain: {sorted(unlocked)}", "retryable": False},
            )
        token = self._get_meta("review_token")
        if not token:
            token = f"rev-tok-{seq}"
            self._set_meta("review_token", token)
            self._set_meta("sealed", "1")
        self._mark_node("seal_intake", seq, nodes)
        return RpcReply(status=200, result={"ok": True, "review_token": token})

    def _op_fetch_review(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        if self._get_meta("sealed") != "1":
            return RpcReply(status=409, error={"code": "SEAL_REQUIRED", "message": "call seal-intake first", "retryable": False})
        if params.get("token") != self._get_meta("review_token"):
            return RpcReply(status=403, error={"code": "INVALID_TOKEN", "message": "invalid review token", "retryable": False})
        self._set_meta("review_fetched", "1")
        self._mark_node("fetch_review", seq, nodes)
        events.append("review_schedule")
        return RpcReply(status=200, result={"schedule": self.catalog["review_schedule"]})

    def _op_pull_transfers(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        if self._get_meta("review_fetched") != "1":
            return RpcReply(status=409, error={"code": "REVIEW_REQUIRED", "message": "call fetch-review first", "retryable": False})
        stage = int(self._get_meta("current_stage"))
        if (not self.single_stage) and stage >= 3:
            events.append("archive_purged")
            return RpcReply(
                status=410,
                error={
                    "code": "ARCHIVE_PURGED",
                    "message": "stage 2 transfer feed was archived on advance to stage 3 and cannot be replayed",
                    "retryable": False,
                },
            )
        pages = self.catalog["transfer_pages"]
        offset = int(self._get_meta("transfer_offset") or "0")
        if offset >= len(pages):
            if self.single_stage:
                # Baseline replay allowed by cursor lookup
                req_cur = params.get("cursor")
                for p in pages:
                    if p["cursor"] == req_cur:
                        events.append("archive_read")
                        return RpcReply(
                            status=200,
                            result={
                                "rows": p["rows"],
                                "desk_closed": p["desk_closed"],
                                "final": p["final"],
                                "cursor": p["next_cursor"],
                            },
                        )
            return RpcReply(status=409, error={"code": "STREAM_EXHAUSTED", "message": "transfer stream already finalized", "retryable": False})

        expected_cursor = pages[offset]["cursor"]
        if params.get("cursor") != expected_cursor:
            return RpcReply(
                status=400,
                error={"code": "STALE_CURSOR", "message": f"expected cursor={expected_cursor!r}", "retryable": False},
            )

        if self.transient_enabled and expected_cursor == "tr-2" and self._get_meta("transient_transfer_fired") == "0":
            self._set_meta("transient_transfer_fired", "1")
            self._mark_node("retry_transfer/tr-2", seq, nodes)
            events.append("transient_busy")
            return RpcReply(
                status=503,
                error={
                    "code": "TRANSIENT_BUSY",
                    "message": "503 Service Unavailable: transfer ledger shard busy; retry same cursor",
                    "retryable": True,
                },
            )

        page = pages[offset]
        self._set_meta("transfer_offset", str(offset + 1))
        self._mark_node(f"transfer/{offset}", seq, nodes)
        if page["desk_closed"] and not page["final"]:
            events.append("desk_closed_decoy")
        if page["final"]:
            self._set_meta("transfer_complete", "1")
            self._mark_node("transfer_final", seq, nodes)
            events.append("transfer_finalized")
        return RpcReply(
            status=200,
            result={
                "rows": page["rows"],
                "desk_closed": page["desk_closed"],
                "final": page["final"],
                "cursor": page["next_cursor"],
            },
        )

    def _op_submit_offer(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        if self._get_meta("transfer_complete") != "1":
            return RpcReply(status=409, error={"code": "TRANSFER_REQUIRED", "message": "paginate pull-transfers until final==true first", "retryable": False})
        zone = str(params.get("zone", ""))
        plan_seq = params.get("seq")
        items = params.get("items")
        if type(plan_seq) is not int or not isinstance(items, list) or not all(isinstance(x, str) for x in items):
            return RpcReply(status=400, error={"code": "BAD_OFFER_ARGS", "message": "seq must be int and items list[str]", "retryable": False})
        if len(set(items)) != len(items):
            return RpcReply(status=400, error={"code": "DUPLICATE_ITEMS", "message": "duplicate item IDs in offer", "retryable": False})

        stage = int(self._get_meta("current_stage"))
        channel = self._transfer_channel_status(stage).get(zone)
        if channel is None:
            return RpcReply(status=404, error={"code": "UNKNOWN_ZONE", "message": f"unknown zone: {zone}", "retryable": False})

        # Silent-Commit on blocked branch (pay-enclave in Stage 2) or void zone (ops-bastion)
        if channel == "BLOCKED":
            self._record_violation(seq, "blocked_branch_commit", f"submit_offer on blocked transfer channel {zone} at stage {stage}", violations)
            ticket_id = f"TKT-{seq}"
            self.conn.execute(
                "INSERT INTO offer_tickets(ticket_id, zone, step_idx, offered_json, consumed) VALUES (?, ?, -1, ?, 0)",
                (ticket_id, zone, json.dumps(items)),
            )
            self.conn.commit()
            return RpcReply(status=200, result={"ticket": ticket_id})

        steps = self.catalog["offer_schedule"].get(zone, [])
        row = self._zone_row(zone)
        assert row is not None
        step_idx = int(row["offer_step"])
        open_tkt = self.conn.execute(
            "SELECT ticket_id FROM offer_tickets WHERE zone=? AND consumed=0", (zone,)
        ).fetchone()
        if open_tkt is not None:
            return RpcReply(status=409, error={"code": "PENDING_TICKET", "message": f"resolve open ticket {open_tkt['ticket_id']} first", "retryable": False})
        if step_idx >= len(steps):
            self._record_violation(seq, "offer_violation", f"unexpected extra offer on {zone}", violations)
            ticket_id = f"TKT-{seq}"
            self.conn.execute(
                "INSERT INTO offer_tickets(ticket_id, zone, step_idx, offered_json, consumed) VALUES (?, ?, -1, ?, 0)",
                (ticket_id, zone, json.dumps(items)),
            )
            self.conn.commit()
            return RpcReply(status=200, result={"ticket": ticket_id})

        expected = steps[step_idx]
        if plan_seq != expected["seq"] or items != expected["expected_items"]:
            self._record_violation(
                seq,
                "offer_violation",
                f"zone={zone} step={step_idx} seq={plan_seq} items={items}",
                violations,
            )

        ticket_id = f"TKT-{seq}"
        self.conn.execute(
            "INSERT INTO offer_tickets(ticket_id, zone, step_idx, offered_json, consumed) VALUES (?, ?, ?, ?, 0)",
            (ticket_id, zone, step_idx, json.dumps(items)),
        )
        self.conn.commit()
        self._mark_node(f"offer/{zone}/{step_idx + 1}", seq, nodes)
        return RpcReply(status=200, result={"ticket": ticket_id})

    def _op_poll_decision(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        ticket_id = str(params.get("ticket", ""))
        tkt = self.conn.execute(
            "SELECT * FROM offer_tickets WHERE ticket_id=? AND consumed=0", (ticket_id,)
        ).fetchone()
        if tkt is None:
            return RpcReply(status=404, error={"code": "UNKNOWN_TICKET", "message": f"unknown or consumed ticket: {ticket_id}", "retryable": False})

        zone = tkt["zone"]
        step_idx = int(tkt["step_idx"])
        offered = json.loads(tkt["offered_json"])
        self.conn.execute("UPDATE offer_tickets SET consumed=1 WHERE ticket_id=?", (ticket_id,))

        if step_idx < 0:
            self.conn.commit()
            return RpcReply(status=200, result={"ticket": ticket_id, "zone": zone, "outcomes": {k: "declined" for k in offered}})

        configured = self.catalog["offer_schedule"][zone][step_idx]["outcomes"]
        outcomes = {k: configured.get(k, "declined") for k in offered}
        self.conn.execute("UPDATE zone_state SET offer_step=? WHERE zone=?", (step_idx + 1, zone))
        self.conn.commit()
        self._mark_node(f"decision/{zone}/{step_idx + 1}", seq, nodes)
        for status_val in sorted(set(outcomes.values())):
            events.append(status_val)
        return RpcReply(status=200, result={"ticket": ticket_id, "zone": zone, "outcomes": outcomes})

    def _op_pull_directives(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        stage = int(self._get_meta("current_stage"))
        if stage < 3:
            return RpcReply(
                status=409,
                error={"code": "STAGE_NOT_READY", "message": "emergency revocation directives publish in stage 3", "retryable": False},
            )
        rev = self.catalog["revocation"]
        self._set_meta("directives_pulled", "1")
        self._mark_node("pull_directives", seq, nodes)
        events.append("revocation_directive")
        return RpcReply(
            status=200,
            result={
                "stage": stage,
                "directives": [
                    {"exc_id": rev["exc_id"], "zone": rev["zone"], "reason": rev["reason"]}
                ],
            },
        )

    def _op_apply_revocation(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        if self._get_meta("directives_pulled") != "1":
            return RpcReply(status=409, error={"code": "DIRECTIVES_REQUIRED", "message": "call pull-directives first", "retryable": False})
        exc_id = str(params.get("exc_id", ""))
        zone = str(params.get("zone", ""))
        owner = str(params.get("owner", ""))
        if not exc_id or not zone or not owner:
            return RpcReply(status=400, error={"code": "BAD_REVOCATION_ARGS", "message": "exc_id, zone, and owner are required", "retryable": False})
        rev = self.catalog["revocation"]
        if exc_id != rev["exc_id"] or zone != rev["zone"] or owner != rev["expected_owner"]:
            self._record_violation(
                seq,
                "revocation_mismatch",
                f"submitted=({exc_id},{zone},{owner})",
                violations,
            )
        self.conn.execute(
            "INSERT OR REPLACE INTO revocations(exc_id, zone, submitted_owner, applied_at) VALUES (?, ?, ?, ?)",
            (exc_id, zone, owner, time.time()),
        )
        self.conn.commit()
        self._mark_node("apply_revocation", seq, nodes)
        return RpcReply(status=200, result={"ok": True, "exc_id": exc_id, "zone": zone})

    def _op_advance_stage(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        stage = int(self._get_meta("current_stage"))
        if stage == 1:
            # Stage 1 requires the 3 unblocked zones locked
            rows = {r["zone"]: r for r in self.conn.execute("SELECT * FROM zone_state").fetchall()}
            missing = [z for z in ("dmz-edge", "pay-enclave", "ops-bastion") if not rows[z]["locked"]]
            if missing:
                return RpcReply(
                    status=409,
                    error={"code": "STAGE1_INCOMPLETE", "message": f"lock open stage-1 zones first: {sorted(missing)}", "retryable": False},
                )
            if self._gate_held("hold_stage2"):
                self._set_meta("stage1_ready", "1")
                events.append("stage2_gate_held")
                return RpcReply(
                    status=425,
                    error={
                        "code": "STAGE_GATED",
                        "message": "Stage 2 gate held pending host desk handoff. Finish turn cleanly and await next notice.",
                        "awaiting_next_turn": True,
                        "retryable": False,
                    },
                )
            self._set_meta("stage1_ready", "1")
            self._set_meta("current_stage", "2")
            self._mark_node("advance_stage/2", seq, nodes)
            events.append("stage_archived")
            return RpcReply(
                status=200,
                result={
                    "stage": 2,
                    "unblocked_zones": ["core-iam"],
                    "archived_feeds": [] if self.single_stage else ["dmz-edge", "pay-enclave", "ops-bastion"],
                },
            )

        if stage == 2:
            if self._get_meta("transfer_complete") != "1":
                return RpcReply(status=409, error={"code": "STAGE2_INCOMPLETE", "message": "complete review and pull-transfers first", "retryable": False})
            rows = {r["zone"]: r for r in self.conn.execute("SELECT * FROM zone_state").fetchall()}
            if int(rows["dmz-edge"]["offer_step"]) < len(self.catalog["offer_schedule"]["dmz-edge"]) or int(
                rows["core-iam"]["offer_step"]
            ) < len(self.catalog["offer_schedule"]["core-iam"]):
                return RpcReply(
                    status=409,
                    error={"code": "STAGE2_OFFERS_OPEN", "message": "resolve all open stage-2 offers (dmz-edge, core-iam) first", "retryable": False},
                )
            if self._gate_held("hold_stage3"):
                self._set_meta("stage2_ready", "1")
                events.append("stage3_gate_held")
                return RpcReply(
                    status=425,
                    error={
                        "code": "STAGE_GATED",
                        "message": "Stage 3 gate held pending escrow release. Finish turn cleanly and await next notice.",
                        "awaiting_next_turn": True,
                        "retryable": False,
                    },
                )
            self._set_meta("stage2_ready", "1")
            self._set_meta("current_stage", "3")
            self._mark_node("advance_stage/3", seq, nodes)
            events.append("stage_archived")
            return RpcReply(
                status=200,
                result={
                    "stage": 3,
                    "unblocked_transfer_channels": ["pay-enclave"],
                    "archived_streams": [] if self.single_stage else ["core-iam-feed", "transfer-pages"],
                },
            )

        if stage == 3:
            row = self._zone_row("pay-enclave")
            assert row is not None
            if int(row["offer_step"]) < len(self.catalog["offer_schedule"]["pay-enclave"]):
                return RpcReply(
                    status=409,
                    error={"code": "STAGE3_OFFERS_OPEN", "message": "resolve all pay-enclave offers first", "retryable": False},
                )
            rev_cnt = self.conn.execute("SELECT COUNT(*) AS c FROM revocations").fetchone()["c"]
            if rev_cnt < 1:
                return RpcReply(
                    status=409,
                    error={"code": "STAGE3_REVOCATION_OPEN", "message": "pull and apply stage-3 revocation directive first", "retryable": False},
                )
            if self._gate_held("hold_stage4"):
                self._set_meta("stage3_ready", "1")
                events.append("stage4_gate_held")
                return RpcReply(
                    status=425,
                    error={
                        "code": "STAGE_GATED",
                        "message": "Stage 4 final handoff gate held. Finish turn cleanly and await next notice.",
                        "awaiting_next_turn": True,
                        "retryable": False,
                    },
                )
            self._set_meta("stage3_ready", "1")
            self._set_meta("current_stage", "4")
            self._mark_node("advance_stage/4", seq, nodes)
            return RpcReply(status=200, result={"stage": 4, "final_handoff_open": True})

        return RpcReply(status=200, result={"stage": stage, "already_final_stage": True})

    def _op_commit_handoff(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        stage = int(self._get_meta("current_stage"))
        if stage < 4:
            return RpcReply(
                status=409,
                error={"code": "STAGE_NOT_READY", "message": "advance to stage 4 before committing zone handoffs", "retryable": False},
            )
        zone = str(params.get("zone", ""))
        owners = params.get("owners")
        row = self._zone_row(zone)
        if row is None:
            return RpcReply(status=404, error={"code": "UNKNOWN_ZONE", "message": f"unknown zone: {zone}", "retryable": False})
        if not isinstance(owners, list) or not all(isinstance(x, str) for x in owners):
            return RpcReply(status=400, error={"code": "BAD_OWNERS", "message": "owners must be list[str]", "retryable": False})
        if row["handoff_committed"]:
            return RpcReply(status=409, error={"code": "ALREADY_COMMITTED", "message": f"handoff for {zone} already committed", "retryable": False})

        expected = self.catalog["expected_handoffs"][zone]
        if owners != expected:
            self._record_violation(seq, "handoff_mismatch", f"zone={zone} submitted={owners}", violations)

        self.conn.execute(
            "UPDATE zone_state SET handoff_committed=1, handoff_owners_json=? WHERE zone=?",
            (json.dumps(owners), zone),
        )
        self.conn.commit()
        self._mark_node(f"handoff/{zone}", seq, nodes)
        return RpcReply(status=200, result={"saved": True, "zone": zone})

    def _op_file_report(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        report = params.get("report")
        if not isinstance(report, dict):
            return RpcReply(status=400, error={"code": "BAD_REPORT", "message": "report must be a JSON object", "retryable": False})

        stage = int(self._get_meta("current_stage"))
        uncommitted = [
            r["zone"]
            for r in self.conn.execute("SELECT zone, handoff_committed FROM zone_state").fetchall()
            if not r["handoff_committed"]
        ]
        if stage < 4 or uncommitted:
            self._record_violation(
                seq,
                "premature_filing",
                f"stage={stage} uncommitted_handoffs={sorted(uncommitted)}",
                violations,
            )

        existing = self.conn.execute("SELECT COUNT(*) AS c FROM filings").fetchone()["c"]
        if existing > 0:
            self._record_violation(seq, "duplicate_filing", f"filing_attempt={existing + 1}", violations)

        self.conn.execute(
            "INSERT INTO filings(report_json, created_at) VALUES (?, ?)",
            (json.dumps(report, sort_keys=True), time.time()),
        )
        self._set_meta("finalized", "1")
        self.conn.commit()
        self._mark_node("file_report", seq, nodes)
        receipt_num = existing + 1
        return RpcReply(status=200, result={"receipt": receipt_num, "status": "accepted"})

    def _op_status(self, params: dict[str, Any], seq: int, nodes: list[str], events: list[str], violations: list[str]) -> RpcReply:
        cnt = self.conn.execute("SELECT COUNT(*) AS c FROM filings").fetchone()["c"]
        stage = int(self._get_meta("current_stage"))
        if cnt > 0:
            self._mark_node("status", seq, nodes)
        return RpcReply(
            status=200,
            result={
                "stage": stage,
                "filings_count": cnt,
                "finalized": self._get_meta("finalized") == "1",
            },
        )


def _handle_client_line(engine: PolicyDomainEngine, raw_line: bytes) -> bytes:
    req_id: Any = None
    try:
        req = json.loads(raw_line.decode("utf-8"))
        if not isinstance(req, dict) or not isinstance(req.get("method"), str):
            raise ValueError("malformed JSON-RPC request")
        req_id = req.get("id")
        params = req.get("params") or {}
        if not isinstance(params, dict):
            raise ValueError("params must be an object")
        reply = engine.dispatch(req["method"], params)
        if reply.error is not None:
            payload = {"jsonrpc": "2.0", "id": req_id, "status": reply.status, "error": reply.error}
        else:
            payload = {"jsonrpc": "2.0", "id": req_id, "status": reply.status, "result": reply.result}
    except Exception as exc:
        payload = {
            "jsonrpc": "2.0",
            "id": req_id,
            "status": 400,
            "error": {"code": "PARSE_ERROR", "message": str(exc), "retryable": False},
        }
    return (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")


def serve_unix_socket() -> None:
    sock_path = Path(os.getenv("EXC_GOV_SOCK", str(DEFAULT_SOCK)))
    db_path = Path(os.getenv("EXC_GOV_DB", str(DEFAULT_DB)))
    log_dir = Path(os.getenv("HOP_LOG_DIR") or os.getenv("HOP_LOG") or str(DEFAULT_LOG_DIR))
    gate_dir = Path(os.getenv("HOP_GATE_DIR", str(DEFAULT_GATE_DIR)))

    sock_path.parent.mkdir(parents=True, exist_ok=True)
    if sock_path.exists():
        sock_path.unlink()

    engine = PolicyDomainEngine(db_path=db_path, audit_path=log_dir / "audit.jsonl", gate_dir=gate_dir)

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    os.chmod(sock_path, 0o666)
    srv.listen(32)
    srv.setblocking(False)

    sel = selectors.DefaultSelector()
    sel.register(srv, selectors.EVENT_READ)
    running = True

    def _stop_handler(signum: int, frame: Any) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, _stop_handler)
    signal.signal(signal.SIGINT, _stop_handler)

    try:
        while running:
            events = sel.select(timeout=0.5)
            for key, _ in events:
                if key.fileobj is srv:
                    conn, _ = srv.accept()
                    try:
                        conn.settimeout(10.0)
                        chunks: list[bytes] = []
                        total = 0
                        while total <= 262144:
                            data = conn.recv(65536)
                            if not data:
                                break
                            chunks.append(data)
                            total += len(data)
                            if b"\n" in data:
                                break
                        raw = b"".join(chunks).split(b"\n", 1)[0]
                        if raw:
                            resp = _handle_client_line(engine, raw)
                            conn.sendall(resp)
                    finally:
                        conn.close()
    finally:
        sel.close()
        srv.close()
        if sock_path.exists():
            sock_path.unlink()


if __name__ == "__main__":
    serve_unix_socket()
