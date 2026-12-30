#!/usr/bin/env python3
"""Organ Transplant Cold-Ischemia 3-Team Handoff Service (m08-med-04-kindness-7).

Architecture: exception-driven domain coordinator, SQLite repository with
context-managed transactions, declarative route table, and typed allocation
normalizer attached to a custom ThreadingHTTPServer subclass.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict, dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import threading
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

from transplant_data import GENESIS_DIGEST, OPENING_ALLOCATIONS, TEAM_EVENTS, TEAM_ORDER

ALLOCATION_SPEC: tuple[tuple[str, Callable[[Any], Any]], ...] = (
    ("cit_min", int),
    ("temp_c", lambda raw: round(float(raw), 1)),
    ("viability", int),
    ("status", str),
)

META_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("opening_locked", "0"),
    ("finalized", "0"),
    ("wipe_count", "0"),
)


class ProtocolFault(Exception):
    """Domain error mapped directly onto an HTTP JSON error response."""

    def __init__(self, status: int, body: dict[str, Any], detail: dict[str, Any] | None = None):
        super().__init__(body.get("error", "protocol_fault"))
        self.status = status
        self.body = body
        self.detail = detail


@dataclass(frozen=True)
class AuditRecord:
    seq: int
    ts: float
    method: str
    path: str
    status: int
    detail: dict[str, Any]


@dataclass(frozen=True)
class ServiceReply:
    status: int
    body: dict[str, Any]
    detail: dict[str, Any] | None = None
    emit_audit: bool = True


class AuditJournal:
    """Append-only JSONL audit writer with monotonic sequence tracking."""

    def __init__(self, log_dir: Path):
        log_dir.mkdir(parents=True, exist_ok=True)
        self._path = log_dir / "audit.jsonl"
        self._mu = threading.RLock()
        self._seq = self._count_existing()

    def _count_existing(self) -> int:
        if not self._path.is_file():
            return 0
        with self._path.open("r", encoding="utf-8") as fh:
            return sum(1 for line in fh if line.strip())

    def append(self, method: str, path: str, status: int, detail: dict[str, Any] | None) -> None:
        with self._mu:
            self._seq += 1
            rec = AuditRecord(
                seq=self._seq,
                ts=round(time.time(), 3),
                method=method,
                path=path,
                status=status,
                detail=detail or {},
            )
            serialized = json.dumps(asdict(rec), separators=(",", ":"))
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(serialized + "\n")


class TransplantRepository:
    """Serialized SQLite persistence layer for transplant team handoffs."""

    def __init__(self, db_path: Path):
        self._db_path = db_path
        self._tx_lock = threading.Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._bootstrap_schema()

    def _bootstrap_schema(self) -> None:
        ddl_statements = (
            """
            CREATE TABLE IF NOT EXISTS session_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS team_handoffs (
                team TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                handoff_digest TEXT NOT NULL,
                allocations_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """,
        )
        with self.transaction() as conn:
            for stmt in ddl_statements:
                conn.execute(stmt)
            conn.executemany(
                "INSERT OR IGNORE INTO session_meta (k, v) VALUES (?, ?)",
                META_DEFAULTS,
            )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._tx_lock:
            conn = sqlite3.connect(self._db_path)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    @staticmethod
    def read_meta_map(conn: sqlite3.Connection) -> dict[str, str]:
        return {k: v for k, v in conn.execute("SELECT k, v FROM session_meta")}

    @staticmethod
    def upsert_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute(
            "INSERT INTO session_meta (k, v) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, value),
        )

    @staticmethod
    def fetch_handoffs(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
        query = (
            "SELECT team, parent_digest, handoff_digest, allocations_json "
            "FROM team_handoffs"
        )
        records: dict[str, dict[str, Any]] = {}
        for team, parent_dg, handoff_dg, raw_alloc in conn.execute(query):
            records[team] = {
                "team": team,
                "parent_digest": parent_dg,
                "handoff_digest": handoff_dg,
                "allocations": json.loads(raw_alloc),
            }
        return records

    @staticmethod
    def record_handoff(
        conn: sqlite3.Connection,
        team: str,
        parent_digest: str,
        handoff_digest: str,
        allocations: dict[str, Any],
    ) -> None:
        conn.execute(
            "INSERT INTO team_handoffs "
            "(team, parent_digest, handoff_digest, allocations_json, committed_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                team,
                parent_digest,
                handoff_digest,
                json.dumps(allocations, sort_keys=True),
                time.time(),
            ),
        )


def compute_handoff_digest(team: str, parent_digest: str, allocations: dict[str, Any]) -> str:
    envelope = {
        "team": team,
        "parent_digest": parent_digest,
        "allocations": allocations,
    }
    encoded = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:24]


def purge_workspace_scratch(workspace: Path) -> int:
    scratch_root = workspace / "work"
    scratch_root.mkdir(parents=True, exist_ok=True)
    purged = 0
    with os.scandir(scratch_root) as entries:
        for entry in list(entries):
            target = Path(entry.path)
            if entry.is_dir(follow_symlinks=False):
                shutil.rmtree(target)
            else:
                target.unlink()
            purged += 1
    return purged


def normalize_allocations(team: str, candidate: Any) -> dict[str, dict[str, Any]]:
    expected_ids = set(OPENING_ALLOCATIONS)
    if not isinstance(candidate, dict) or set(candidate) != expected_ids:
        raise ProtocolFault(400, {"error": "allocations_incomplete"}, {"team": team})

    clean: dict[str, dict[str, Any]] = {}
    for oid in sorted(expected_ids):
        row = candidate[oid]
        if not isinstance(row, dict):
            raise ProtocolFault(400, {"error": f"invalid_entry:{oid}"}, {"team": team})
        try:
            clean[oid] = {field: caster(row[field]) for field, caster in ALLOCATION_SPEC}
        except (KeyError, TypeError, ValueError) as exc:
            raise ProtocolFault(400, {"error": f"malformed_fields:{oid}"}, {"team": team}) from exc
    return clean


class TransplantCoordinator:
    """Route-table driven coordinator enforcing 3-team cold-ischemia continuity."""

    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.repo = TransplantRepository(db_path)
        self.journal = AuditJournal(log_dir)
        self.workspace = workspace
        self._routes: tuple[tuple[str, re.Pattern[str], Callable[..., ServiceReply]], ...] = (
            ("GET", re.compile(r"^/health$"), self._on_health),
            ("GET", re.compile(r"^/api/transplant/status$"), self._on_status),
            ("GET", re.compile(r"^/api/transplant/opening$"), self._on_opening),
            ("GET", re.compile(r"^/api/transplant/events/(?P<team>[^/]*)$"), self._on_events),
            ("GET", re.compile(r"^/api/transplant/checkpoint/(?P<team>[^/]*)$"), self._on_checkpoint),
            ("POST", re.compile(r"^/api/transplant/handoff$"), self._on_handoff),
            ("POST", re.compile(r"^/api/transplant/finalize$"), self._on_finalize),
        )

    def dispatch(self, method: str, path: str, body: dict[str, Any] | None, body_valid: bool) -> ServiceReply:
        if method == "POST" and not body_valid:
            return ServiceReply(400, {"error": "invalid_json"})

        for route_method, pattern, handler in self._routes:
            if route_method != method:
                continue
            hit = pattern.match(path)
            if hit is not None:
                try:
                    return handler(body=body, **hit.groupdict())
                except ProtocolFault as fault:
                    return ServiceReply(fault.status, fault.body, detail=fault.detail)

        return ServiceReply(404, {"error": "not_found"})

    def _on_health(self, **_: Any) -> ServiceReply:
        return ServiceReply(200, {"status": "ok", "service": "transplant_ho"}, emit_audit=False)

    def _on_status(self, **_: Any) -> ServiceReply:
        with self.repo.transaction() as conn:
            meta = self.repo.read_meta_map(conn)
            handoffs = self.repo.fetch_handoffs(conn)
        return ServiceReply(
            200,
            {
                "opening_locked": meta.get("opening_locked") == "1",
                "finalized": meta.get("finalized") == "1",
                "wipe_count": int(meta.get("wipe_count") or "0"),
                "committed_teams": [t for t in TEAM_ORDER if t in handoffs],
            },
        )

    def _on_opening(self, **_: Any) -> ServiceReply:
        with self.repo.transaction() as conn:
            meta = self.repo.read_meta_map(conn)
        if meta.get("opening_locked") == "1":
            raise ProtocolFault(410, {"error": "opening_locked_after_procurement_handoff"})
        return ServiceReply(
            200,
            {
                "genesis_digest": GENESIS_DIGEST,
                "team_order": list(TEAM_ORDER),
                "allocations": OPENING_ALLOCATIONS,
            },
        )

    def _on_events(self, team: str, **_: Any) -> ServiceReply:
        if team not in TEAM_EVENTS:
            raise ProtocolFault(404, {"error": f"unknown_team:{team}"})
        return ServiceReply(
            200,
            {"team": team, "events": TEAM_EVENTS[team]},
            detail={"team": team},
        )

    def _on_checkpoint(self, team: str, **_: Any) -> ServiceReply:
        with self.repo.transaction() as conn:
            handoffs = self.repo.fetch_handoffs(conn)
        record = handoffs.get(team)
        if record is None:
            raise ProtocolFault(404, {"error": f"checkpoint_not_found:{team}"})
        return ServiceReply(200, record, detail={"team": team})

    def _on_handoff(self, body: dict[str, Any], **_: Any) -> ServiceReply:
        team = body.get("team")
        parent_digest = body.get("parent_digest")
        if team not in TEAM_ORDER:
            raise ProtocolFault(400, {"error": "invalid_team"}, {"team": team})

        with self.repo.transaction() as conn:
            handoffs = self.repo.fetch_handoffs(conn)
            if team in handoffs:
                raise ProtocolFault(409, {"error": f"team_already_committed:{team}"}, {"team": team})

            stage_idx = len(handoffs)
            expected_team = TEAM_ORDER[stage_idx]
            if team != expected_team:
                raise ProtocolFault(
                    409,
                    {"error": "out_of_order_team", "expected_team": expected_team},
                    {"team": team, "expected_team": expected_team},
                )

            expected_parent = (
                GENESIS_DIGEST
                if stage_idx == 0
                else handoffs[TEAM_ORDER[stage_idx - 1]]["handoff_digest"]
            )
            if parent_digest != expected_parent:
                raise ProtocolFault(
                    409,
                    {"error": "parent_digest_mismatch"},
                    {"team": team, "reason": "parent_digest_mismatch"},
                )

            normalized = normalize_allocations(team, body.get("allocations"))
            digest = compute_handoff_digest(team, parent_digest, normalized)
            self.repo.record_handoff(conn, team, parent_digest, digest, normalized)
            self.repo.upsert_meta(conn, "opening_locked", "1")
            meta = self.repo.read_meta_map(conn)
            next_wipes = int(meta.get("wipe_count") or "0") + 1
            self.repo.upsert_meta(conn, "wipe_count", str(next_wipes))

        wiped = purge_workspace_scratch(self.workspace)
        return ServiceReply(
            200,
            {
                "team": team,
                "parent_digest": parent_digest,
                "handoff_digest": digest,
                "opening_locked": True,
                "workspace_work_wiped": True,
                "wiped_entries": wiped,
            },
            detail={"team": team, "handoff_digest": digest, "wiped_entries": wiped},
        )

    def _on_finalize(self, body: dict[str, Any], **_: Any) -> ServiceReply:
        with self.repo.transaction() as conn:
            handoffs = self.repo.fetch_handoffs(conn)
            meta = self.repo.read_meta_map(conn)
            if "IMPLANT" not in handoffs:
                raise ProtocolFault(409, {"error": "implant_handoff_required"})
            if meta.get("finalized") == "1":
                raise ProtocolFault(409, {"error": "already_finalized"})
            supplied = body.get("final_handoff_digest")
            if supplied != handoffs["IMPLANT"]["handoff_digest"]:
                raise ProtocolFault(409, {"error": "final_digest_mismatch"})
            self.repo.upsert_meta(conn, "finalized", "1")
            chain = {t: handoffs[t]["handoff_digest"] for t in TEAM_ORDER}

        return ServiceReply(
            200,
            {"finalized": True, "chain_digests": chain},
            detail={"final_handoff_digest": supplied},
        )


class TransplantHTTPServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], coordinator: TransplantCoordinator):
        self.coordinator = coordinator
        super().__init__(server_address, TransplantRequestHandler)


class TransplantRequestHandler(BaseHTTPRequestHandler):
    server: TransplantHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _decode_body(self) -> tuple[dict[str, Any] | None, bool]:
        raw_len = int(self.headers.get("Content-Length", "0"))
        payload_bytes = self.rfile.read(raw_len) if raw_len > 0 else b""
        try:
            parsed = json.loads(payload_bytes.decode("utf-8"))
        except Exception:
            return None, False
        return (parsed, True) if isinstance(parsed, dict) else (None, False)

    def _serve(self, method: str) -> None:
        path = urlparse(self.path).path
        body, ok = self._decode_body() if method == "POST" else (None, True)
        reply = self.server.coordinator.dispatch(method, path, body, ok)

        wire = json.dumps(reply.body, indent=2).encode("utf-8")
        self.send_response(reply.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(wire)))
        self.end_headers()
        self.wfile.write(wire)

        if reply.emit_audit:
            self.server.coordinator.journal.append(method, path, reply.status, reply.detail)

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")


def parse_cli() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Transplant Cold-Ischemia Handoff HTTP Server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8978)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/transplant_ho/transplant.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    return parser.parse_args()


def main() -> None:
    cfg = parse_cli()
    coordinator = TransplantCoordinator(cfg.db, cfg.log_dir, cfg.workspace)
    httpd = TransplantHTTPServer((cfg.host, cfg.port), coordinator)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
