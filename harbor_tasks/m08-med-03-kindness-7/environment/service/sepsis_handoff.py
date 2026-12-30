#!/usr/bin/env python3
"""Root-isolated 3-shift ICU Antibiotic Stewardship Handoff Service (m08-med-03-kindness-7).

Architecture: IntEnum shift state progression, separated AuditSink and
StewardshipLedger persistence objects, and a controller using structural
pattern matching over URL segments.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from enum import IntEnum
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from typing import Any
from urllib.parse import urlparse

import sepsis_wards as W


class WardShift(IntEnum):
    DAY = 0
    EVENING = 1
    NIGHT = 2

    @classmethod
    def parse(cls, token: str) -> WardShift | None:
        try:
            return cls[token.upper()]
        except KeyError:
            return None


@dataclass(frozen=True)
class CheckpointRow:
    shift: str
    cumulative_mg: dict[str, Any]
    checkpoint_hash: str


class AuditSink:
    """Thread-safe append-only HTTP audit log."""

    def __init__(self, log_dir: Path):
        log_dir.mkdir(parents=True, exist_ok=True)
        self._file = log_dir / "http_audit.jsonl"
        self._lock = threading.Lock()
        self._seq = 0

    def record(self, method: str, path: str, status: int, req_body: dict[str, Any] | None = None) -> None:
        with self._lock:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req_body,
            }
            with self._file.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry) + "\n")


class StewardshipLedger:
    """SQLite storage and scratch-space manager for ICU antibiotic handoffs."""

    def __init__(self, db_path: Path, workspace: Path):
        self._db_path = db_path
        self._workspace = workspace
        self._db_lock = threading.Lock()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_tables()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path)

    def _init_tables(self) -> None:
        with self._db_lock, self._connect() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS handoffs("
                "shift TEXT PRIMARY KEY, doses TEXT, hsh TEXT)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)"
            )
            conn.executemany(
                "INSERT OR IGNORE INTO meta VALUES (?, ?)",
                [("idx", "0"), ("closed", "0")],
            )
            conn.commit()

    def current_shift_index(self) -> int:
        with self._db_lock, self._connect() as conn:
            row = conn.execute("SELECT v FROM meta WHERE k='idx'").fetchone()
            return int(row[0])

    def load_checkpoint(self, shift_name: str) -> CheckpointRow | None:
        with self._db_lock, self._connect() as conn:
            row = conn.execute(
                "SELECT doses, hsh FROM handoffs WHERE shift=?",
                (shift_name,),
            ).fetchone()
        if row is None:
            return None
        return CheckpointRow(
            shift=shift_name,
            cumulative_mg=json.loads(row[0]),
            checkpoint_hash=row[1],
        )

    def save_handoff(self, shift_name: str, doses: dict[str, Any], digest: str, next_idx: int) -> None:
        serialized = json.dumps(doses, sort_keys=True)
        with self._db_lock, self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO handoffs VALUES (?, ?, ?)",
                (shift_name, serialized, digest),
            )
            conn.execute("UPDATE meta SET v=? WHERE k='idx'", (str(next_idx),))
            conn.commit()
        self._purge_work_dir()

    def mark_closed(self) -> None:
        with self._db_lock, self._connect() as conn:
            conn.execute("UPDATE meta SET v='1' WHERE k='closed'")
            conn.commit()

    def _purge_work_dir(self) -> None:
        work_root = self._workspace / "work"
        if not work_root.exists():
            return
        for entry in work_root.iterdir():
            if entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
            else:
                entry.unlink(missing_ok=True)


class SepsisWorkflowController:
    """Domain controller coordinating the DAY -> EVENING -> NIGHT ICU workflow."""

    def __init__(self, ledger: StewardshipLedger, audit: AuditSink):
        self.ledger = ledger
        self.audit = audit
        self._expected_beds = frozenset(W.OPENING_MG.keys())

    @staticmethod
    def _compute_hash(shift_name: str, doses: dict[str, Any]) -> str:
        payload = f"{shift_name}:{json.dumps(doses, sort_keys=True)}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:14]

    def _handle_opening(self) -> tuple[int, dict[str, Any]]:
        if self.ledger.current_shift_index() > 0:
            return 403, {"error": "opening_locked_after_day_handoff"}
        return 200, {"shift": "DAY", "cumulative_mg": W.OPENING_MG}

    def _handle_orders(self, raw_shift: str) -> tuple[int, dict[str, Any]]:
        shift = WardShift.parse(raw_shift)
        active = self.ledger.current_shift_index()
        if shift is None or shift.value != active:
            return 403, {"error": "shift_not_active"}
        return 200, {"shift": shift.name, "orders": W.SHIFT_ORDERS[shift.name]}

    def _handle_checkpoint(self, raw_shift: str) -> tuple[int, dict[str, Any]]:
        cp = self.ledger.load_checkpoint(raw_shift.upper())
        if cp is None:
            return 404, {"error": "no_checkpoint"}
        return 200, {
            "shift": cp.shift,
            "cumulative_mg": cp.cumulative_mg,
            "checkpoint_hash": cp.checkpoint_hash,
        }

    def _handle_handoff(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        idx = self.ledger.current_shift_index()
        if idx >= len(WardShift):
            return 409, {"error": "all_shifts_done"}

        active_shift = WardShift(idx)
        doses = body.get("cumulative_mg")
        if not isinstance(doses, dict) or frozenset(doses.keys()) != self._expected_beds:
            return 400, {"error": "must_include_all_8_beds"}

        if active_shift > WardShift.DAY:
            prev_shift = WardShift(active_shift.value - 1)
            prev_cp = self.ledger.load_checkpoint(prev_shift.name)
            if prev_cp is None or body.get("parent_hash") != prev_cp.checkpoint_hash:
                return 403, {"error": "parent_hash_mismatch"}

        digest = self._compute_hash(active_shift.name, doses)
        self.ledger.save_handoff(active_shift.name, doses, digest, idx + 1)
        return 200, {
            "shift": active_shift.name,
            "checkpoint_hash": digest,
            "workspace_work_wiped": True,
        }

    def _handle_close(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if self.ledger.current_shift_index() < len(WardShift):
            return 409, {"error": "incomplete_shifts"}
        night_cp = self.ledger.load_checkpoint(WardShift.NIGHT.name)
        if night_cp is None or body.get("night_hash") != night_cp.checkpoint_hash:
            return 403, {"error": "night_hash_mismatch"}
        self.ledger.mark_closed()
        return 200, {"status": "CLOSED", "seal": W.SEAL_CODE}

    def dispatch(self, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any], bool]:
        parts = [seg for seg in path.split("/") if seg]
        match (method, parts):
            case ("GET", ["health"]):
                return 200, {"ok": True}, False
            case ("GET", ["api", "icu", "opening"]):
                code, payload = self._handle_opening()
                return code, payload, True
            case ("GET", ["api", "icu", "orders", raw_shift]):
                code, payload = self._handle_orders(raw_shift)
                return code, payload, True
            case ("GET", ["api", "icu", "checkpoint", raw_shift]):
                code, payload = self._handle_checkpoint(raw_shift)
                return code, payload, True
            case ("POST", ["api", "icu", "handoff"]):
                code, payload = self._handle_handoff(body or {})
                return code, payload, True
            case ("POST", ["api", "icu", "close"]):
                code, payload = self._handle_close(body or {})
                return code, payload, True
            case _:
                return 404, {"error": "not_found"}, True


class SepsisHTTPServer(ThreadingHTTPServer):
    def __init__(self, addr: tuple[str, int], controller: SepsisWorkflowController):
        self.controller = controller
        super().__init__(addr, SepsisRequestHandler)


class SepsisRequestHandler(BaseHTTPRequestHandler):
    server: SepsisHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _read_payload(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _respond(self, code: int, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        code, payload, should_audit = self.server.controller.dispatch("GET", path, None)
        if should_audit:
            self.server.controller.audit.record("GET", path, code, None)
        self._respond(code, payload)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        body = self._read_payload()
        code, payload, should_audit = self.server.controller.dispatch("POST", path, body)
        if should_audit:
            self.server.controller.audit.record("POST", path, code, body)
        self._respond(code, payload)


def main() -> None:
    parser = argparse.ArgumentParser(description="ICU Antibiotic Stewardship 3-Shift Handoff Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8964)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()

    ledger = StewardshipLedger(args.db, args.workspace)
    audit = AuditSink(args.log_dir)
    controller = SepsisWorkflowController(ledger, audit)
    httpd = SepsisHTTPServer((args.host, args.port), controller)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
