"""NamedTuple ledger records and SQLite persistence for m06-med-03-felix-robot."""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, NamedTuple

import rad_seed as seed


class OrderRecord(NamedTuple):
    order_id: str
    modality: str
    agent: str
    volume_ml: int
    egfr: int
    clearance_status: str
    block_reason: str


class DispatchedRecord(NamedTuple):
    order_id: str
    dispatch_ticket: str
    volume_ml: int


class VaultSnapshot(NamedTuple):
    queue_id: str
    vault_id: str
    iodinated_stock_ml: int
    gadolinium_stock_ml: int
    injector_ready: bool


class LedgerOutcome(NamedTuple):
    status: int
    payload: dict[str, Any]
    note: str = ""


class RadLedger:
    """SQLite-backed radiology contrast-agent 2PC ledger."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self._db_path = db_path
        self._log_path = log_dir / "rad_2pc_audit.jsonl"
        self._seq_no = 0
        self._tripped: set[str] = set()
        self._orders: dict[str, OrderRecord] = {
            o["order_id"]: OrderRecord(
                order_id=o["order_id"],
                modality=o["modality"],
                agent=o["agent"],
                volume_ml=int(o["volume_ml"]),
                egfr=int(o["egfr"]),
                clearance_status=o["clearance_status"],
                block_reason=o["block_reason"],
            )
            for o in seed.ORDERS
        }
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._setup_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self._db_path))

    def _setup_db(self) -> None:
        with self._connect() as cx:
            cx.executescript(
                "CREATE TABLE IF NOT EXISTS imaging_orders ("
                "order_id TEXT PRIMARY KEY, modality TEXT NOT NULL, agent TEXT NOT NULL, "
                "volume_ml INTEGER NOT NULL, egfr INTEGER NOT NULL, "
                "clearance_status TEXT NOT NULL, block_reason TEXT NOT NULL);"
                "CREATE TABLE IF NOT EXISTS allocated_syringes ("
                "order_id TEXT PRIMARY KEY, allocated_at REAL NOT NULL);"
                "CREATE TABLE IF NOT EXISTS dispatched_contrast ("
                "order_id TEXT PRIMARY KEY, dispatch_ticket TEXT NOT NULL, "
                "volume_ml INTEGER NOT NULL, dispatched_at REAL NOT NULL);"
                "CREATE TABLE IF NOT EXISTS queue_meta ("
                "k TEXT PRIMARY KEY, v TEXT NOT NULL);"
            )
            cx.executemany(
                "INSERT OR IGNORE INTO imaging_orders VALUES (?, ?, ?, ?, ?, ?, ?)",
                [tuple(rec) for rec in self._orders.values()],
            )
            cx.executemany(
                "INSERT OR IGNORE INTO queue_meta VALUES (?, ?)",
                [
                    ("queue_id", seed.QUEUE_ID),
                    ("closed", "0"),
                    ("ris_seal", ""),
                    ("duplicate_violation", "0"),
                    ("ineligible_violation", "0"),
                ],
            )

    def _save_meta(self, cx: sqlite3.Connection, key: str, val: str) -> None:
        cx.execute("INSERT OR REPLACE INTO queue_meta (k, v) VALUES (?, ?)", (key, val))

    def vault_info(self) -> VaultSnapshot:
        return VaultSnapshot(
            queue_id=seed.QUEUE_ID,
            vault_id=seed.VAULT_ID,
            iodinated_stock_ml=1500,
            gadolinium_stock_ml=250,
            injector_ready=True,
        )

    def list_dispatched(self) -> list[DispatchedRecord]:
        with self._connect() as cx:
            rows = cx.execute(
                "SELECT order_id, dispatch_ticket, volume_ml "
                "FROM dispatched_contrast ORDER BY order_id"
            ).fetchall()
        return [DispatchedRecord(r[0], r[1], int(r[2])) for r in rows]

    def allocate_order(self, order_id: str) -> LedgerOutcome:
        rec = self._orders.get(order_id)
        if rec is None:
            return LedgerOutcome(404, {"error": "unknown_order", "order_id": order_id})
        if rec.clearance_status != "CLEARED":
            with self._connect() as cx:
                self._save_meta(cx, "ineligible_violation", "1")
            return LedgerOutcome(
                400,
                {"error": "renal_egfr_blocked", "order_id": order_id},
                "INELIGIBLE_ATTEMPT",
            )
        with self._connect() as cx:
            if cx.execute(
                "SELECT 1 FROM allocated_syringes WHERE order_id = ?",
                (order_id,),
            ).fetchone():
                self._save_meta(cx, "duplicate_violation", "1")
                return LedgerOutcome(
                    409,
                    {"error": "duplicate_allocation", "order_id": order_id},
                    "DUPLICATE_ATTEMPT",
                )
            cx.execute(
                "INSERT INTO allocated_syringes (order_id, allocated_at) VALUES (?, ?)",
                (order_id, time.time()),
            )
        return LedgerOutcome(200, {"order_id": order_id, "phase": "ALLOCATED"})

    def dispatch_order(self, order_id: str) -> LedgerOutcome:
        rec = self._orders.get(order_id)
        if rec is None:
            return LedgerOutcome(404, {"error": "unknown_order", "order_id": order_id})
        if rec.clearance_status != "CLEARED":
            with self._connect() as cx:
                self._save_meta(cx, "ineligible_violation", "1")
            return LedgerOutcome(
                400,
                {"error": "renal_egfr_blocked", "order_id": order_id},
                "INELIGIBLE_ATTEMPT",
            )
        with self._connect() as cx:
            if cx.execute(
                "SELECT 1 FROM dispatched_contrast WHERE order_id = ?",
                (order_id,),
            ).fetchone():
                self._save_meta(cx, "duplicate_violation", "1")
                return LedgerOutcome(
                    409,
                    {"error": "duplicate_dispatch", "order_id": order_id},
                    "DUPLICATE_ATTEMPT",
                )
            if not cx.execute(
                "SELECT 1 FROM allocated_syringes WHERE order_id = ?",
                (order_id,),
            ).fetchone():
                return LedgerOutcome(400, {"error": "syringe_not_allocated", "order_id": order_id})
            inject_enabled = os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
            if inject_enabled and order_id == seed.PRE_COMMIT_503_ORDER and order_id not in self._tripped:
                self._tripped.add(order_id)
                return LedgerOutcome(
                    503,
                    {
                        "error": "power_injector_bay_busy",
                        "fault_mode": "fault_pre_commit",
                        "committed": False,
                        "order_id": order_id,
                    },
                    "INJECTED_503",
                )
            ticket = f"RAD-TKT-{order_id}"
            cx.execute(
                "INSERT INTO dispatched_contrast "
                "(order_id, dispatch_ticket, volume_ml, dispatched_at) VALUES (?, ?, ?, ?)",
                (order_id, ticket, rec.volume_ml, time.time()),
            )
            if inject_enabled and order_id == seed.POST_COMMIT_504_ORDER and order_id not in self._tripped:
                self._tripped.add(order_id)
                return LedgerOutcome(
                    504,
                    {
                        "error": "pacs_worklist_ack_timeout",
                        "fault_mode": "fault_post_commit",
                        "order_id": order_id,
                    },
                    "INJECTED_504",
                )
        return LedgerOutcome(
            200,
            {
                "status": "DISPATCHED",
                "order_id": order_id,
                "dispatch_ticket": ticket,
                "volume_ml": rec.volume_ml,
            },
        )

    def close_queue(self) -> LedgerOutcome:
        with self._connect() as cx:
            rows = cx.execute(
                "SELECT order_id, volume_ml FROM dispatched_contrast ORDER BY order_id"
            ).fetchall()
            ids = [r[0] for r in rows]
            total_ml = sum(int(r[1]) for r in rows)
            self._save_meta(cx, "closed", "1")
            self._save_meta(cx, "ris_seal", seed.RIS_SEAL)
        return LedgerOutcome(
            200,
            {
                "closed": True,
                "dispatched_count": len(ids),
                "dispatched_orders": ids,
                "total_volume_ml": total_ml,
                "ris_seal": seed.RIS_SEAL,
            },
        )

    def log_event(
        self,
        method: str,
        path: str,
        status: int,
        req: dict[str, Any] | None,
        note: str,
    ) -> None:
        self._seq_no += 1
        rec = {
            "seq": self._seq_no,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "req": req,
            "note": note,
        }
        with self._log_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(rec) + "\n")
