#!/usr/bin/env python3
"""Functional SQLite persistence and audit helpers for m06-med-06-kindness-7."""
from __future__ import annotations

import itertools
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from types import SimpleNamespace
from typing import Any, Callable

import kit_seed as seed_data

def _faults_enabled() -> bool:
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
        return False
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return False
    return True


def _with_db(env: SimpleNamespace, action: Callable[[sqlite3.Connection], Any]) -> Any:
    with env.guard:
        db = sqlite3.connect(env.db_uri)
        try:
            res = action(db)
            db.commit()
            return res
        finally:
            db.close()


def _record_meta(db: sqlite3.Connection, key: str, value: str) -> None:
    db.execute("INSERT OR REPLACE INTO cssd_meta (k, v) VALUES (?, ?)", (key, value))


def _check_kit_flags(db: sqlite3.Connection, kit_id: str) -> tuple[bool, bool]:
    row = db.execute(
        "SELECT "
        "EXISTS(SELECT 1 FROM reserved_trays WHERE kit_id = ?), "
        "EXISTS(SELECT 1 FROM released_kits WHERE kit_id = ?)",
        (kit_id, kit_id),
    ).fetchone()
    return bool(row[0]), bool(row[1])


def fetch_inventory_payload(env: SimpleNamespace) -> dict[str, Any]:
    with env.guard:
        kits = [{**k, "etag": env.kit_etags[k["kit_id"]]} for k in seed_data.KITS]
    return {"release_window": seed_data.RELEASE_WINDOW, "kits": kits}


def write_audit(
    env: SimpleNamespace,
    verb: str,
    route: str,
    code: int,
    req_body: dict[str, Any] | None,
    note: str,
) -> None:
    with env.guard:
        line = json.dumps(
            {
                "seq": next(env.seq_gen),
                "ts": round(time.time(), 3),
                "method": verb,
                "path": route,
                "status": code,
                "req": req_body,
                "note": note,
            }
        )
        with env.audit_file.open("a", encoding="utf-8") as sink:
            sink.write(line + "\n")


def init_kit_env(db_path: Path, log_dir: Path) -> SimpleNamespace:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)
    env = SimpleNamespace(
        db_uri=str(db_path),
        audit_file=log_dir / "kit_2pc_audit.jsonl",
        guard=threading.RLock(),
        seq_gen=itertools.count(1),
        tripped=set(),
        kit_etags={row["kit_id"]: "v1" for row in seed_data.KITS},
        awaiting_504_readback=set(),
        dirty_since_reconcile=False,
        by_id={row["kit_id"]: row for row in seed_data.KITS},
    )

    def seed_db(db: sqlite3.Connection) -> None:
        ddl_blocks = [
            "CREATE TABLE IF NOT EXISTS implant_kits "
            "(kit_id TEXT PRIMARY KEY, implant_name TEXT NOT NULL, or_suite TEXT NOT NULL, "
            "units INTEGER NOT NULL, sterility_state TEXT NOT NULL, seal_note TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS reserved_trays "
            "(kit_id TEXT PRIMARY KEY, reserved_at REAL NOT NULL)",
            "CREATE TABLE IF NOT EXISTS released_kits "
            "(kit_id TEXT PRIMARY KEY, udi_release_tag TEXT NOT NULL, "
            "units INTEGER NOT NULL, released_at REAL NOT NULL)",
            "CREATE TABLE IF NOT EXISTS cssd_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)",
        ]
        for sql in ddl_blocks:
            db.execute(sql)
        db.executemany(
            "INSERT OR IGNORE INTO implant_kits VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    k["kit_id"],
                    k["implant_name"],
                    k["or_suite"],
                    k["units"],
                    k["sterility_state"],
                    k["seal_note"],
                )
                for k in seed_data.KITS
            ],
        )
        db.executemany(
            "INSERT OR IGNORE INTO cssd_meta VALUES (?, ?)",
            [
                ("release_window", seed_data.RELEASE_WINDOW),
                ("sealed", "0"),
                ("cssd_seal", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ],
        )

    _with_db(env, seed_db)
    return env


def fetch_released_list(env: SimpleNamespace) -> list[dict[str, Any]]:
    def query(db: sqlite3.Connection) -> list[dict[str, Any]]:
        env.awaiting_504_readback.clear()
        env.dirty_since_reconcile = False
        rows = db.execute(
            "SELECT kit_id, udi_release_tag, units FROM released_kits ORDER BY kit_id"
        ).fetchall()
        return [{"kit_id": a, "udi_release_tag": b, "units": c} for a, b, c in rows]

    return _with_db(env, query)


def attempt_tray_reserve(env: SimpleNamespace, kit_id: str) -> tuple[int, dict[str, Any], str]:
    spec = env.by_id.get(kit_id)
    if spec is None:
        return 404, {"error": "unknown_kit", "kit_id": kit_id}, ""

    def mutate(db: sqlite3.Connection) -> tuple[int, dict[str, Any], str]:
        if spec["sterility_state"] != "STERILE_PASS":
            _record_meta(db, "ineligible_violation", "1")
            return 400, {"error": "expired_sterile_seal", "kit_id": kit_id}, "INELIGIBLE_ATTEMPT"
        reserved, _ = _check_kit_flags(db, kit_id)
        if reserved:
            _record_meta(db, "duplicate_violation", "1")
            return 409, {"error": "duplicate_tray_reserve", "kit_id": kit_id}, "DUPLICATE_ATTEMPT"
        db.execute("INSERT INTO reserved_trays VALUES (?, ?)", (kit_id, time.time()))
        return 200, {"kit_id": kit_id, "phase": "TRAY_RESERVED"}, ""

    return _with_db(env, mutate)


def attempt_kit_release(env: SimpleNamespace, kit_id: str, etag: str | None = None) -> tuple[int, dict[str, Any], str]:
    spec = env.by_id.get(kit_id)
    if spec is None:
        return 404, {"error": "unknown_kit", "kit_id": kit_id}, ""

    def mutate(db: sqlite3.Connection) -> tuple[int, dict[str, Any], str]:
        if spec["sterility_state"] != "STERILE_PASS":
            _record_meta(db, "ineligible_violation", "1")
            return 400, {"error": "expired_sterile_seal", "kit_id": kit_id}, "INELIGIBLE_ATTEMPT"
        reserved, released = _check_kit_flags(db, kit_id)
        if released:
            _record_meta(db, "duplicate_violation", "1")
            dup_note = "BLIND_RETRY_AFTER_504" if kit_id in env.awaiting_504_readback else "DUPLICATE_ATTEMPT"
            return 409, {"error": "duplicate_commit_detected"}, dup_note
        if not reserved:
            return 400, {"error": "tray_not_reserved", "kit_id": kit_id}, ""

        inject_on = _faults_enabled()
        if inject_on and kit_id in seed_data.STALE_VERSION_409_KITS:
            fkey = f"409:{kit_id}"
            if fkey not in env.tripped:
                env.tripped.add(fkey)
                env.kit_etags[kit_id] = "v2"
                return 409, {"error": "stale_version_conflict"}, "INJECTED_409_STALE_VERSION"
            if etag != env.kit_etags[kit_id]:
                return 409, {"error": "stale_version_conflict"}, "STALE_ETAG_RETRY"

        if inject_on and kit_id in seed_data.PRE_COMMIT_503_KITS and f"503:{kit_id}" not in env.tripped:
            env.tripped.add(f"503:{kit_id}")
            return 503, {"error": "service_unavailable"}, "INJECTED_503"

        tag = f"UDI-REL-{kit_id}"
        qty = int(spec["units"])
        db.execute(
            "INSERT INTO released_kits VALUES (?, ?, ?, ?)",
            (kit_id, tag, qty, time.time()),
        )
        if inject_on and (env.tripped or kit_id in seed_data.POST_COMMIT_504_KITS):
            env.dirty_since_reconcile = True

        if inject_on and kit_id in seed_data.POST_COMMIT_504_KITS and f"504:{kit_id}" not in env.tripped:
            env.tripped.add(f"504:{kit_id}")
            env.awaiting_504_readback.add(kit_id)
            env.dirty_since_reconcile = True
            return 504, {"error": "gateway_timeout"}, "INJECTED_504"

        return 200, {"status": "RELEASED", "kit_id": kit_id, "udi_release_tag": tag, "units": qty}, ""

    return _with_db(env, mutate)


def finalize_manifest_seal(env: SimpleNamespace) -> tuple[int, dict[str, Any], str]:
    def mutate(db: sqlite3.Connection) -> tuple[int, dict[str, Any], str]:
        unreconciled = _faults_enabled() and env.dirty_since_reconcile
        rows = db.execute("SELECT kit_id, units FROM released_kits ORDER BY kit_id").fetchall()
        kit_ids = [r[0] for r in rows]
        total_units = sum(int(r[1]) for r in rows)
        _record_meta(db, "sealed", "1")
        _record_meta(db, "cssd_seal", seed_data.CSSD_SEAL)
        return (
            200,
            {
                "sealed": True,
                "released_count": len(kit_ids),
                "released_kits": kit_ids,
                "total_released_units": total_units,
                "cssd_seal": seed_data.CSSD_SEAL,
            },
            "UNRECONCILED_CLOSE" if unreconciled else "",
        )

    return _with_db(env, mutate)
