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

FAULT_SPECS: dict[tuple[str, str], tuple[int, str, str, str]] = {
    (seed_data.PRE_COMMIT_503_KIT, "pre"): (
        503,
        "rfid_cabinet_lock_busy",
        "fault_pre_commit",
        "INJECTED_503",
    ),
    (seed_data.POST_COMMIT_504_KIT, "post"): (
        504,
        "or_handoff_ack_timeout",
        "fault_post_commit",
        "INJECTED_504",
    ),
}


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


def _consume_fault(env: SimpleNamespace, kit_id: str, phase: str) -> tuple[int, dict[str, Any], str] | None:
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
        return None
    spec = FAULT_SPECS.get((kit_id, phase))
    if spec is None or kit_id in env.tripped:
        return None
    env.tripped.add(kit_id)
    code, err_slug, mode_key, note_tag = spec
    body: dict[str, Any] = {"error": err_slug, "fault_mode": mode_key, "kit_id": kit_id}
    if phase == "pre":
        body["committed"] = False
    return code, body, note_tag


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


def attempt_kit_release(env: SimpleNamespace, kit_id: str) -> tuple[int, dict[str, Any], str]:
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
            return 409, {"error": "duplicate_kit_release", "kit_id": kit_id}, "DUPLICATE_ATTEMPT"
        if not reserved:
            return 400, {"error": "tray_not_reserved", "kit_id": kit_id}, ""
        pre_fault = _consume_fault(env, kit_id, "pre")
        if pre_fault is not None:
            return pre_fault
        tag = f"UDI-REL-{kit_id}"
        qty = int(spec["units"])
        db.execute(
            "INSERT INTO released_kits VALUES (?, ?, ?, ?)",
            (kit_id, tag, qty, time.time()),
        )
        post_fault = _consume_fault(env, kit_id, "post")
        if post_fault is not None:
            return post_fault
        return 200, {"status": "RELEASED", "kit_id": kit_id, "udi_release_tag": tag, "units": qty}, ""

    return _with_db(env, mutate)


def finalize_manifest_seal(env: SimpleNamespace) -> tuple[int, dict[str, Any], str]:
    def mutate(db: sqlite3.Connection) -> tuple[int, dict[str, Any], str]:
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
            "",
        )

    return _with_db(env, mutate)
