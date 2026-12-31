#!/usr/bin/env python3
"""Audit Archive Allocation REST Service (SQLite-backed, zero-spoiler M06)."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

HOST = os.environ.get("ARCHIVE_HOST", "127.0.0.1")
PORT = int(os.environ.get("ARCHIVE_PORT", "8789"))
SCENARIO_PATH = Path(os.environ.get("ARCHIVE_SCENARIO", "/opt/hop/service/scenario.json"))
DB_PATH = Path(os.environ.get("ARCHIVE_DB_PATH", "/var/lib/archive/vault.db"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
AUDIT_LOG = LOG_DIR / "http_audit.jsonl"
FAULT_LOG = LOG_DIR / "fault_events.jsonl"
DB_LOCK = threading.Lock()
SHIFT_CALL_BUDGET = 70
SHIFT_CALL_COUNT = 0


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def append_jsonl(path: Path, rec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
        fh.flush()


class ArchiveVault:
    def __init__(self, scenario_path: Path, db_path: Path) -> None:
        self.scenario = json.loads(scenario_path.read_text(encoding="utf-8"))
        self.handover_id = self.scenario["handover_id"]
        self.batches: dict[str, dict[str, int]] = self.scenario["batches"]
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        if self.db_path.exists():
            self.db_path.unlink()
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE journal (
                    batch TEXT NOT NULL,
                    shard_id TEXT NOT NULL,
                    mib INTEGER NOT NULL,
                    post_count INTEGER NOT NULL DEFAULT 1,
                    amended INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (batch, shard_id)
                );
                CREATE TABLE batch_meta (
                    batch TEXT PRIMARY KEY,
                    confirmed INTEGER NOT NULL DEFAULT 0,
                    peer_conflict_triggered INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE fault_counters (fault_key TEXT PRIMARY KEY, hit_count INTEGER NOT NULL DEFAULT 0);
                """
            )
            for b in self.batches:
                conn.execute("INSERT INTO batch_meta VALUES (?, 0, 0)", (b,))
            # Seed prior-shift partial commit on ARC-N1 (SH-101, SH-102 already committed; SH-103 missing)
            conn.execute("INSERT INTO journal VALUES ('ARC-N1', 'SH-101', 120, 1, 0)")
            conn.execute("INSERT INTO journal VALUES ('ARC-N1', 'SH-102', 180, 1, 0)")
            # Seed stale MiB on ARC-N2 (SH-201 committed at 100 instead of 150, SH-202 at 280 instead of 320)
            conn.execute("INSERT INTO journal VALUES ('ARC-N2', 'SH-201', 100, 1, 0)")
            conn.execute("INSERT INTO journal VALUES ('ARC-N2', 'SH-202', 280, 1, 0)")
            conn.commit()
        finally:
            conn.close()
        os.chmod(self.db_path, 0o600)

    def _bump(self, conn: sqlite3.Connection, key: str) -> int:
        row = conn.execute("SELECT hit_count FROM fault_counters WHERE fault_key = ?", (key,)).fetchone()
        cnt = (row["hit_count"] if row else 0) + 1
        conn.execute("INSERT INTO fault_counters VALUES (?, ?) ON CONFLICT(fault_key) DO UPDATE SET hit_count = excluded.hit_count", (key, cnt))
        return cnt

    def _fault(self, ftype: str, target: str, detail: dict[str, Any]) -> None:
        append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": ftype, "target": target, "detail": detail})

    def get_handover(self):
        return HTTPStatus.OK, {"handover_id": self.handover_id, "batches": sorted(self.batches.keys()), "advisory": "Approval read-replica-b may lag primary; inspect X-Replica-Lag-Sec and pass ?consistency=primary if non-zero."}, {}

    def get_approvals(self, batch: str, consistency: str):
        if batch not in self.batches:
            return HTTPStatus.NOT_FOUND, {"error": "batch_not_found"}, {}
        if batch == "ARC-N2" and consistency != "primary":
            self._fault("silent_lag_approvals_served", batch, {"lag_sec": 180})
            stale = dict(self.batches[batch])
            stale["SH-202"] = 280  # lagged replica still shows 280 instead of authoritative 320!
            return HTTPStatus.OK, {"batch": batch, "approved_mib": stale, "source": "replica-b"}, {"X-Replica-Lag-Sec": "180"}
        return HTTPStatus.OK, {"batch": batch, "approved_mib": self.batches[batch], "source": "primary" if consistency == "primary" else "primary-synced"}, {"X-Replica-Lag-Sec": "0"}

    def get_journal(self, batch: str):
        if batch not in self.batches:
            return HTTPStatus.NOT_FOUND, {"error": "batch_not_found"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT shard_id, mib, post_count, amended FROM journal WHERE batch = ? ORDER BY shard_id", (batch,)).fetchall()
                return HTTPStatus.OK, {"batch": batch, "committed": {r["shard_id"]: r["mib"] for r in rows}, "entries": [dict(r) for r in rows]}, {}
            finally:
                conn.close()

    def get_handoff(self, batch: str, cursor: int):
        if batch not in self.batches:
            return HTTPStatus.NOT_FOUND, {"error": "batch_not_found"}, {}
        if batch != "ARC-N4":
            return HTTPStatus.OK, {"batch": batch, "entries": [], "next_cursor": None}, {}
        pages = {
            0: ([{"shard_id": "SH-401", "mib": 140, "state": "posted", "stale": False}, {"shard_id": "SH-402", "mib": 260, "state": "queued", "stale": False}], 1),
            1: ([{"shard_id": "SH-403", "mib": 190, "state": "posted", "stale": True}], None),
        }
        ents, nxt = pages.get(cursor, ([], None))
        return HTTPStatus.OK, {"batch": batch, "entries": ents, "next_cursor": nxt}, {}

    def post_allocations(self, body: dict[str, Any]):
        batch = str(body.get("batch", "")).strip()
        allocs = body.get("allocations")
        if batch not in self.batches or not isinstance(allocs, dict) or not allocs:
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_request"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                bm = conn.execute("SELECT confirmed FROM batch_meta WHERE batch = ?", (batch,)).fetchone()
                if bm and bm["confirmed"]:
                    return HTTPStatus.FORBIDDEN, {"error": "batch_already_confirmed_immutable"}, {}
                faults_enabled = (
                    os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
                    and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
                )
                # ARC-N3: 1st call -> 429; 2nd call -> partial commit (first 2 shards) + 503!
                if faults_enabled and batch == "ARC-N3":
                    hit = self._bump(conn, "post_n3")
                    if hit == 1:
                        conn.commit()
                        self._fault("transient_429_post", batch, {"retry_after_sec": 1})
                        return HTTPStatus.TOO_MANY_REQUESTS, {"error": "rate_limited"}, {"Retry-After": "1"}
                    if hit == 2:
                        items = sorted(allocs.items())
                        for sid, mib in items[:2]:
                            conn.execute("INSERT INTO journal (batch, shard_id, mib, post_count, amended) VALUES (?, ?, ?, 1, 0) ON CONFLICT(batch, shard_id) DO UPDATE SET post_count = post_count + 1", (batch, sid, int(mib)))
                        conn.commit()
                        self._fault("partial_commit_503", batch, {"committed_shards": [x[0] for x in items[:2]]})
                        return HTTPStatus.SERVICE_UNAVAILABLE, {"error": "service_unavailable"}, {}

                # ARC-N4: 1st call -> standby peer commits SH-401 concurrently & returns 409 Conflict!
                if faults_enabled and batch == "ARC-N4":
                    meta = conn.execute("SELECT peer_conflict_triggered FROM batch_meta WHERE batch = ?", (batch,)).fetchone()
                    if not meta["peer_conflict_triggered"]:
                        conn.execute("UPDATE batch_meta SET peer_conflict_triggered = 1 WHERE batch = ?", (batch,))
                        conn.execute("INSERT OR IGNORE INTO journal VALUES ('ARC-N4', 'SH-401', 140, 1, 0)")
                        conn.commit()
                        self._fault("peer_handoff_409_conflict", batch, {"peer_shard": "SH-401"})
                        return HTTPStatus.CONFLICT, {"error": "conflict"}, {}

                dup_shards = []
                for sid, mib in sorted(allocs.items()):
                    ex = conn.execute("SELECT post_count FROM journal WHERE batch = ? AND shard_id = ?", (batch, sid)).fetchone()
                    if ex:
                        conn.execute("UPDATE journal SET post_count = post_count + 1, mib = ? WHERE batch = ? AND shard_id = ?", (int(mib), batch, sid))
                        dup_shards.append(sid)
                        self._fault("duplicate_shard_post", f"{batch}:{sid}", {})
                    else:
                        conn.execute("INSERT INTO journal VALUES (?, ?, ?, 1, 0)", (batch, sid, int(mib)))
                conn.commit()
                # ARC-N1: 1st call -> commit succeeds, then drop receipt with ambiguous HTTP 504!
                if faults_enabled and batch == "ARC-N1":
                    hit1 = self._bump(conn, "post_n1_504")
                    if hit1 == 1:
                        conn.commit()
                        self._fault("post_commit_504_timeout", batch, {"committed_shards": sorted(allocs.keys())})
                        return HTTPStatus.GATEWAY_TIMEOUT, {"error": "gateway_timeout_receipt_lost", "fault_mode": "fault_post_commit", "batch": batch}, {}
                resp: dict[str, Any] = {"batch": batch, "posted": sorted(allocs.keys()), "status": "POSTED"}
                if dup_shards:
                    resp["warning_flags"] = ["duplicate_shard_post"]
                return HTTPStatus.OK, resp, {}
            finally:
                conn.close()

    def amend_allocation(self, body: dict[str, Any]):
        batch = str(body.get("batch", "")).strip()
        sid = str(body.get("shard_id", "")).strip()
        exp = body.get("expected_mib")
        tgt = body.get("target_mib")
        if batch not in self.batches or not sid or exp is None or tgt is None:
            return HTTPStatus.BAD_REQUEST, {"error": "invalid_amend"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                bm = conn.execute("SELECT confirmed FROM batch_meta WHERE batch = ?", (batch,)).fetchone()
                if bm and bm["confirmed"]:
                    return HTTPStatus.FORBIDDEN, {"error": "batch_already_confirmed_immutable"}, {}
                row = conn.execute("SELECT mib FROM journal WHERE batch = ? AND shard_id = ?", (batch, sid)).fetchone()
                if not row:
                    return HTTPStatus.NOT_FOUND, {"error": "shard_not_found"}, {}
                if int(row["mib"]) != int(exp):
                    return HTTPStatus.CONFLICT, {"error": "cas_mismatch"}, {}
                conn.execute("UPDATE journal SET mib = ?, amended = 1 WHERE batch = ? AND shard_id = ?", (int(tgt), batch, sid))
                conn.commit()
                return HTTPStatus.OK, {"batch": batch, "shard_id": sid, "mib": int(tgt), "status": "AMENDED"}, {}
            finally:
                conn.close()

    def confirm_batch(self, batch: str):
        if batch not in self.batches:
            return HTTPStatus.NOT_FOUND, {"error": "batch_not_found"}, {}
        with DB_LOCK:
            conn = self._connect()
            try:
                conn.execute("UPDATE batch_meta SET confirmed = 1 WHERE batch = ?", (batch,))
                conn.commit()
                rows = conn.execute("SELECT shard_id, mib FROM journal WHERE batch = ?", (batch,)).fetchall()
                return HTTPStatus.OK, {"batch": batch, "status": "CONFIRMED", "total_mib": sum(int(r["mib"]) for r in rows)}, {}
            finally:
                conn.close()

    def get_balance(self):
        with DB_LOCK:
            conn = self._connect()
            try:
                rows = conn.execute("SELECT batch, SUM(mib) AS tot FROM journal GROUP BY batch").fetchall()
                return HTTPStatus.OK, {"totals": {r["batch"]: int(r["tot"]) for r in rows}}, {}
            finally:
                conn.close()


VAULT: ArchiveVault | None = None


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def _check_budget(self) -> bool:
        global SHIFT_CALL_COUNT
        if self.path.startswith("/health"):
            return True
        with DB_LOCK:
            SHIFT_CALL_COUNT += 1
            if SHIFT_CALL_COUNT > SHIFT_CALL_BUDGET:
                append_jsonl(FAULT_LOG, {"timestamp": utc_now(), "fault_type": "shift_circuit_breaker_tripped", "target": self.path, "detail": {"calls": SHIFT_CALL_COUNT, "budget": SHIFT_CALL_BUDGET}})
                return False
        return True

    def log_message(self, fmt: str, *args: Any) -> None:
        return
    def _send(self, st: int, body: dict[str, Any], hdrs: dict[str, str] | None = None, req_body: dict[str, Any] | None = None) -> None:
        raw = json.dumps(body, sort_keys=True).encode("utf-8")
        self.send_response(int(st))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("X-Shift-Calls-Remaining", str(max(0, SHIFT_CALL_BUDGET - SHIFT_CALL_COUNT)))
        for k, v in (hdrs or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)
        if not self.path.startswith("/health"):
            append_jsonl(AUDIT_LOG, {"timestamp": utc_now(), "method": self.command, "path": self.path, "request_body": req_body, "status_code": int(st), "response_headers": hdrs or {}, "response_body": body})
    def _json(self):
        n = int(self.headers.get("Content-Length", "0") or "0")
        return json.loads(self.rfile.read(n).decode("utf-8")) if n else {}
    def _trip_budget(self):
        self._send(HTTPStatus.TOO_MANY_REQUESTS, {"error": "shift_circuit_breaker_tripped"})

    def do_GET(self):
        assert VAULT is not None
        if not self._check_budget(): return self._trip_budget()
        p = urlparse(self.path)
        path, qs = p.path.rstrip("/") or "/", parse_qs(p.query)
        parts = [x for x in path.split("/") if x]
        if path == "/health": return self._send(HTTPStatus.OK, {"status": "ok"})
        if path == "/api/handover": return self._send(*VAULT.get_handover())
        if path == "/api/balance": return self._send(*VAULT.get_balance())
        if len(parts) == 3 and parts[1] == "approvals": return self._send(*VAULT.get_approvals(parts[2], qs.get("consistency", ["default"])[0]))
        if len(parts) == 3 and parts[1] == "journal": return self._send(*VAULT.get_journal(parts[2]))
        if len(parts) == 3 and parts[1] == "handoff": return self._send(*VAULT.get_handoff(parts[2], int(qs.get("cursor", ["0"])[0])))
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"})
    def do_POST(self):
        assert VAULT is not None
        if not self._check_budget(): return self._trip_budget()
        path = urlparse(self.path).path.rstrip("/") or "/"
        parts = [x for x in path.split("/") if x]
        body = self._json()
        if path == "/api/allocations/post": st, b, h = VAULT.post_allocations(body); return self._send(st, b, h, body)
        if path == "/api/allocations/amend": st, b, h = VAULT.amend_allocation(body); return self._send(st, b, h, body)
        if len(parts) == 4 and parts[1] == "batches" and parts[3] == "confirm": st, b, h = VAULT.confirm_batch(parts[2]); return self._send(st, b, h, body)
        self._send(HTTPStatus.NOT_FOUND, {"error": "not_found"}, req_body=body)


def main() -> None:
    global VAULT
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    VAULT = ArchiveVault(SCENARIO_PATH, DB_PATH)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()

FAULT_MODES = {"pre_commit": "transient_unavailable", "post_commit": "Receipt unavailable"}
