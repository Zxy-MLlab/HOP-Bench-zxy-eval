#!/usr/bin/env python3
"""Root-isolated 3-shift Treasury Nostro Reconciliation & Checkpoint Service (m08-fin-01).

Architecture: CQRS command/query dataclasses dispatched via
functools.singledispatchmethod over a thread-safe SQLite treasury ledger and
JSONL audit recorder.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from functools import singledispatchmethod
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

import nostro_data as D

DESK_SEQUENCE: tuple[str, ...] = ("TOKYO", "LONDON", "NEW_YORK")
REQUIRED_ACCOUNTS: frozenset[str] = frozenset(D.OPENING_BALANCES_USD.keys())


@dataclass(frozen=True)
class HealthQuery:
    pass


@dataclass(frozen=True)
class OpeningQuery:
    pass


@dataclass(frozen=True)
class ShiftEventsQuery:
    shift_code: str


@dataclass(frozen=True)
class CheckpointQuery:
    shift_code: str


@dataclass(frozen=True)
class HandoffCommand:
    payload: dict[str, Any]


@dataclass(frozen=True)
class FinalizeCommand:
    payload: dict[str, Any]


@dataclass(frozen=True)
class UnknownRouteQuery:
    pass


@dataclass(frozen=True)
class BusResponse:
    status: int
    body: dict[str, Any]
    audit_enabled: bool = True


class TreasuryLedger:
    """Thread-safe SQLite store and ephemeral workspace cleaner."""

    def __init__(self, db_path: Path, workspace: Path):
        self._db_path = db_path
        self._workspace = workspace
        self._lock = threading.Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS checkpoints("
                "shift TEXT PRIMARY KEY, payload TEXT, digest TEXT)"
            )
            conn.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")
            conn.execute("INSERT OR IGNORE INTO meta VALUES ('active_shift_idx','0')")
            conn.execute("INSERT OR IGNORE INTO meta VALUES ('sealed','0')")
            conn.commit()

    def active_index(self) -> int:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            val = conn.execute("SELECT v FROM meta WHERE k='active_shift_idx'").fetchone()[0]
            return int(val)

    def read_checkpoint(self, shift: str) -> tuple[dict[str, Any], str] | None:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT payload, digest FROM checkpoints WHERE shift=?",
                (shift,),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row[0]), str(row[1])

    def read_digest(self, shift: str) -> str | None:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT digest FROM checkpoints WHERE shift=?",
                (shift,),
            ).fetchone()
        return str(row[0]) if row is not None else None

    def commit_shift(self, shift: str, balances: dict[str, Any], digest: str, next_index: int) -> None:
        serialized = json.dumps(balances, sort_keys=True)
        with self._lock, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO checkpoints VALUES (?,?,?)",
                (shift, serialized, digest),
            )
            conn.execute(
                "UPDATE meta SET v=? WHERE k='active_shift_idx'",
                (str(next_index),),
            )
            conn.commit()
        self._clear_scratch_workspace()

    def mark_sealed(self) -> None:
        with self._lock, sqlite3.connect(self._db_path) as conn:
            conn.execute("UPDATE meta SET v='1' WHERE k='sealed'")
            conn.commit()

    def _clear_scratch_workspace(self) -> None:
        scratch = self._workspace / "work"
        if not scratch.exists():
            return
        for child in scratch.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)


class HttpAuditLog:
    """Sequential JSONL audit trail for all non-health requests."""

    def __init__(self, log_dir: Path):
        log_dir.mkdir(parents=True, exist_ok=True)
        self._target = log_dir / "http_audit.jsonl"
        self._lock = threading.Lock()
        self._seq = 0

    def write(self, method: str, path: str, status: int, req_body: dict[str, Any] | None) -> None:
        with self._lock:
            self._seq += 1
            record = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req_body,
            }
            with self._target.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")


class NostroCommandBus:
    """CQRS handler dispatching typed query and command messages."""

    def __init__(self, ledger: TreasuryLedger):
        self._ledger = ledger

    @singledispatchmethod
    def execute(self, message: Any) -> BusResponse:
        return BusResponse(404, {"error": "not_found"})

    @execute.register
    def _(self, _msg: HealthQuery) -> BusResponse:
        return BusResponse(200, {"ok": True}, audit_enabled=False)

    @execute.register
    def _(self, _msg: OpeningQuery) -> BusResponse:
        if self._ledger.active_index() > 0:
            return BusResponse(403, {"error": "opening_closed_after_tokyo_handoff_use_checkpoint"})
        return BusResponse(200, {"shift": "TOKYO", "opening_balances_usd": D.OPENING_BALANCES_USD})

    @execute.register
    def _(self, msg: ShiftEventsQuery) -> BusResponse:
        shift = msg.shift_code.upper()
        if shift not in DESK_SEQUENCE:
            return BusResponse(404, {"error": "unknown_shift"})
        idx = self._ledger.active_index()
        if DESK_SEQUENCE.index(shift) != idx:
            active = DESK_SEQUENCE[idx] if idx < len(DESK_SEQUENCE) else "CLOSED"
            return BusResponse(403, {"error": "shift_not_active", "active_shift": active})
        return BusResponse(200, {"shift": shift, "events": D.SHIFT_EVENTS[shift]})

    @execute.register
    def _(self, msg: CheckpointQuery) -> BusResponse:
        shift = msg.shift_code.upper()
        found = self._ledger.read_checkpoint(shift)
        if found is None:
            return BusResponse(404, {"error": "checkpoint_not_found"})
        balances, digest = found
        return BusResponse(200, {"shift": shift, "balances_usd": balances, "digest": digest})

    @execute.register
    def _(self, cmd: HandoffCommand) -> BusResponse:
        idx = self._ledger.active_index()
        if idx >= len(DESK_SEQUENCE):
            return BusResponse(409, {"error": "all_shifts_closed"})

        shift = DESK_SEQUENCE[idx]
        balances = cmd.payload.get("balances_usd")
        if not isinstance(balances, dict) or frozenset(balances.keys()) != REQUIRED_ACCOUNTS:
            return BusResponse(400, {"error": "balances_usd_must_cover_all_8_accounts"})

        if idx > 0:
            prev_shift = DESK_SEQUENCE[idx - 1]
            expected_digest = self._ledger.read_digest(prev_shift)
            if cmd.payload.get("parent_digest") != expected_digest:
                return BusResponse(
                    403,
                    {"error": "missing_or_wrong_parent_digest", "expected_from": prev_shift},
                )

        canonical = json.dumps(balances, sort_keys=True)
        digest = hashlib.sha256(f"{shift}:{canonical}".encode("utf-8")).hexdigest()[:14]
        self._ledger.commit_shift(shift, balances, digest, idx + 1)
        next_shift = DESK_SEQUENCE[idx + 1] if idx + 1 < len(DESK_SEQUENCE) else "READY_TO_SEAL"
        return BusResponse(
            200,
            {
                "handed_off": shift,
                "digest": digest,
                "next_shift": next_shift,
                "workspace_work_wiped": True,
            },
        )

    @execute.register
    def _(self, cmd: FinalizeCommand) -> BusResponse:
        idx = self._ledger.active_index()
        if idx < len(DESK_SEQUENCE):
            return BusResponse(409, {"error": "shifts_incomplete", "active_shift": DESK_SEQUENCE[idx]})
        ny_digest = self._ledger.read_digest("NEW_YORK")
        if ny_digest is None or cmd.payload.get("final_digest") != ny_digest:
            return BusResponse(403, {"error": "final_digest_mismatch"})
        self._ledger.mark_sealed()
        return BusResponse(200, {"status": "SEALED", "seal": D.FINAL_SEAL, "final_digest": ny_digest})


def decode_route_message(method: str, path: str, body: dict[str, Any] | None) -> Any:
    if method == "GET":
        if path == "/health":
            return HealthQuery()
        if path == "/api/nostro/opening":
            return OpeningQuery()
        if path.startswith("/api/nostro/shift/"):
            return ShiftEventsQuery(path.rsplit("/", 1)[-1])
        if path.startswith("/api/nostro/checkpoint/"):
            return CheckpointQuery(path.rsplit("/", 1)[-1])
    elif method == "POST":
        if path == "/api/nostro/handoff":
            return HandoffCommand(body or {})
        if path == "/api/nostro/finalize":
            return FinalizeCommand(body or {})
    return UnknownRouteQuery()


class NostroHTTPServer(ThreadingHTTPServer):
    def __init__(self, addr: tuple[str, int], bus: NostroCommandBus, audit: HttpAuditLog):
        self.bus = bus
        self.audit = audit
        super().__init__(addr, NostroRequestHandler)


class NostroRequestHandler(BaseHTTPRequestHandler):
    server: NostroHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _handle(self, method: str) -> None:
        path = urlparse(self.path).path
        body: dict[str, Any] | None = None
        if method == "POST":
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

        msg = decode_route_message(method, path, body)
        res = self.server.bus.execute(msg)
        if res.audit_enabled:
            self.server.audit.write(method, path, res.status, body)

        wire = json.dumps(res.body).encode("utf-8")
        self.send_response(res.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")


def main() -> None:
    parser = argparse.ArgumentParser(description="Treasury Nostro 3-Shift Reconciliation Service")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8961)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    args = parser.parse_args()

    ledger = TreasuryLedger(args.db, args.workspace)
    bus = NostroCommandBus(ledger)
    audit = HttpAuditLog(args.log_dir)
    server = NostroHTTPServer((args.host, args.port), bus, audit)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
