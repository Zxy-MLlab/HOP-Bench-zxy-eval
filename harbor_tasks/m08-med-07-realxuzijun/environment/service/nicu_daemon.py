#!/usr/bin/env python3
"""Root HTTP + SQLite daemon for NICU Ventilator Parameter 3-Shift Continuity (m08-med-07-realxuzijun).

Architecture: Threaded WSGI application using structural pattern matching over
path segments, an Enum-driven shift phase machine, NamedTuple responses, and a
dedicated SQLite continuity store.
"""

from __future__ import annotations

import argparse
from enum import Enum
import hashlib
from http import HTTPStatus
import json
from pathlib import Path
import shutil
from socketserver import ThreadingMixIn
import sqlite3
import threading
import time
from typing import Any, NamedTuple
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

from nicu_bassinets import GENESIS_DIGEST, OPENING_BASSINETS, SHIFT_ORDER, SHIFT_ORDERS


class ShiftPhase(Enum):
    DAY = 0
    SWING = 1
    NIGHT = 2
    COMPLETED = 3

    @classmethod
    def from_commit_count(cls, count: int) -> ShiftPhase:
        mapping = {0: cls.DAY, 1: cls.SWING, 2: cls.NIGHT}
        return mapping.get(count, cls.COMPLETED)


class Outcome(NamedTuple):
    code: int
    payload: dict[str, Any]
    audit_detail: dict[str, Any] | None = None
    audit: bool = True


class ShiftCheckpoint(NamedTuple):
    shift: str
    parent_digest: str
    handoff_digest: str
    bassinets: dict[str, Any]

    def to_wire(self) -> dict[str, Any]:
        return {
            "shift": self.shift,
            "parent_digest": self.parent_digest,
            "handoff_digest": self.handoff_digest,
            "bassinets": self.bassinets,
        }


def compute_shift_digest(shift: str, parent_digest: str, bassinets: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"shift": shift, "parent_digest": parent_digest, "bassinets": bassinets},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()[:24]


def coerce_bassinet_entry(entry: dict[str, Any]) -> dict[str, Any]:
    return {
        "fio2_pct": int(entry["fio2_pct"]),
        "peep_cmh2o": round(float(entry["peep_cmh2o"]), 1),
        "pip_cmh2o": int(entry["pip_cmh2o"]),
        "rr_bpm": int(entry["rr_bpm"]),
        "driving_pressure": round(float(entry["driving_pressure"]), 1),
        "oxygenation_alert": str(entry["oxygenation_alert"]),
    }


def sanitize_bassinets_map(raw_map: Any) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    expected_ids = set(OPENING_BASSINETS.keys())
    if not isinstance(raw_map, dict) or set(raw_map.keys()) != expected_ids:
        return None, "bassinets_incomplete"

    normalized: dict[str, dict[str, Any]] = {}
    for bid in sorted(expected_ids):
        item = raw_map[bid]
        if not isinstance(item, dict):
            return None, f"invalid_entry:{bid}"
        try:
            normalized[bid] = coerce_bassinet_entry(item)
        except (KeyError, TypeError, ValueError):
            return None, f"malformed_fields:{bid}"
    return normalized, None


def clear_work_tree(workspace: Path) -> int:
    work_dir = workspace / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    for node in list(work_dir.iterdir()):
        if node.is_dir() and not node.is_symlink():
            shutil.rmtree(node)
        else:
            node.unlink()
        count += 1
    return count


class NicuContinuityEngine:
    """Thread-safe WSGI application implementing the 3-shift NICU state machine."""

    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.db_path = db_path
        self.workspace = workspace
        self.audit_file = log_dir / "audit.jsonl"
        self._guard = threading.Lock()

        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._prepare_database()
        self._seq = self._initial_seq()

    def _prepare_database(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS continuity_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shift_handoffs (
                    shift TEXT PRIMARY KEY,
                    parent_digest TEXT NOT NULL,
                    handoff_digest TEXT NOT NULL,
                    bassinets_json TEXT NOT NULL,
                    committed_at REAL NOT NULL
                );
                INSERT OR IGNORE INTO continuity_meta (k, v) VALUES ('opening_locked', '0');
                INSERT OR IGNORE INTO continuity_meta (k, v) VALUES ('closed', '0');
                INSERT OR IGNORE INTO continuity_meta (k, v) VALUES ('wipe_count', '0');
                """
            )
            conn.commit()
        finally:
            conn.close()

    def _initial_seq(self) -> int:
        if not self.audit_file.exists():
            return 0
        raw_lines = self.audit_file.read_text(encoding="utf-8").splitlines()
        return len([ln for ln in raw_lines if ln.strip()])

    def _append_audit(self, method: str, path: str, outcome: Outcome) -> None:
        if not outcome.audit:
            return
        self._seq += 1
        row = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": outcome.code,
            "detail": outcome.audit_detail or {},
        }
        with self.audit_file.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row, separators=(",", ":")) + "\n")

    def _read_snapshot(self, conn: sqlite3.Connection) -> tuple[dict[str, str], dict[str, ShiftCheckpoint]]:
        meta = dict(conn.execute("SELECT k, v FROM continuity_meta").fetchall())
        checkpoints: dict[str, ShiftCheckpoint] = {}
        rows = conn.execute(
            "SELECT shift, parent_digest, handoff_digest, bassinets_json FROM shift_handoffs"
        ).fetchall()
        for shift, parent_dg, handoff_dg, raw_json in rows:
            checkpoints[shift] = ShiftCheckpoint(
                shift=shift,
                parent_digest=parent_dg,
                handoff_digest=handoff_dg,
                bassinets=json.loads(raw_json),
            )
        return meta, checkpoints

    def _set_flag(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO continuity_meta (k, v) VALUES (?, ?) "
            "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def _handle_handoff(self, conn: sqlite3.Connection, body: dict[str, Any]) -> Outcome:
        shift = body.get("shift")
        parent_digest = body.get("parent_digest")
        if shift not in SHIFT_ORDER:
            return Outcome(400, {"error": "invalid_shift"}, {"shift": shift})

        meta, checkpoints = self._read_snapshot(conn)
        if shift in checkpoints:
            return Outcome(409, {"error": f"shift_already_committed:{shift}"}, {"shift": shift})

        phase = ShiftPhase.from_commit_count(len(checkpoints))
        if phase is ShiftPhase.COMPLETED or phase.name != shift:
            expected_shift = SHIFT_ORDER[len(checkpoints)]
            return Outcome(
                409,
                {"error": "out_of_order_shift", "expected_shift": expected_shift},
                {"shift": shift, "expected_shift": expected_shift},
            )

        required_parent = (
            GENESIS_DIGEST
            if phase is ShiftPhase.DAY
            else checkpoints[SHIFT_ORDER[phase.value - 1]].handoff_digest
        )
        if parent_digest != required_parent:
            return Outcome(
                409,
                {"error": "parent_digest_mismatch"},
                {"shift": shift, "reason": "parent_digest_mismatch"},
            )

        normalized, err = sanitize_bassinets_map(body.get("bassinets"))
        if err is not None or normalized is None:
            return Outcome(400, {"error": err or "bassinets_incomplete"}, {"shift": shift})

        digest = compute_shift_digest(shift, parent_digest, normalized)
        conn.execute(
            "INSERT INTO shift_handoffs "
            "(shift, parent_digest, handoff_digest, bassinets_json, committed_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (shift, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
        )
        self._set_flag(conn, "opening_locked", "1")
        wipes = int(meta.get("wipe_count") or "0") + 1
        self._set_flag(conn, "wipe_count", str(wipes))
        conn.commit()

        wiped_entries = clear_work_tree(self.workspace)
        return Outcome(
            200,
            {
                "shift": shift,
                "parent_digest": parent_digest,
                "handoff_digest": digest,
                "opening_locked": True,
                "workspace_work_wiped": True,
                "wiped_entries": wiped_entries,
            },
            {"shift": shift, "handoff_digest": digest, "wiped_entries": wiped_entries},
        )

    def _handle_close(self, conn: sqlite3.Connection, body: dict[str, Any]) -> Outcome:
        meta, checkpoints = self._read_snapshot(conn)
        if "NIGHT" not in checkpoints:
            return Outcome(409, {"error": "night_handoff_required"})
        if meta.get("closed") == "1":
            return Outcome(409, {"error": "already_closed"})
        final_digest = body.get("final_digest")
        if final_digest != checkpoints["NIGHT"].handoff_digest:
            return Outcome(409, {"error": "final_digest_mismatch"})

        self._set_flag(conn, "closed", "1")
        conn.commit()
        chain = {s: checkpoints[s].handoff_digest for s in SHIFT_ORDER}
        return Outcome(200, {"closed": True, "chain_digests": chain}, {"final_digest": final_digest})

    def _route_request(self, method: str, path: str, body: dict[str, Any] | None, valid_json: bool) -> Outcome:
        segments = [seg for seg in path.split("/") if seg]
        if method == "GET" and segments == ["health"]:
            return Outcome(200, {"status": "ok", "service": "nicu_shift"}, audit=False)

        if method == "POST" and not valid_json:
            return Outcome(400, {"error": "invalid_json"})

        conn = sqlite3.connect(self.db_path)
        try:
            match (method, segments):
                case ("GET", ["api", "nicu", "status"]):
                    meta, cps = self._read_snapshot(conn)
                    return Outcome(
                        200,
                        {
                            "opening_locked": meta.get("opening_locked") == "1",
                            "closed": meta.get("closed") == "1",
                            "wipe_count": int(meta.get("wipe_count") or "0"),
                            "committed_shifts": [s for s in SHIFT_ORDER if s in cps],
                        },
                    )
                case ("GET", ["api", "nicu", "opening"]):
                    meta, _ = self._read_snapshot(conn)
                    if meta.get("opening_locked") == "1":
                        return Outcome(410, {"error": "opening_locked_after_day_handoff"})
                    return Outcome(
                        200,
                        {
                            "genesis_digest": GENESIS_DIGEST,
                            "shift_order": list(SHIFT_ORDER),
                            "bassinets": OPENING_BASSINETS,
                        },
                    )
                case ("GET", ["api", "nicu", "orders", shift]):
                    if shift not in SHIFT_ORDERS:
                        return Outcome(404, {"error": f"unknown_shift:{shift}"})
                    return Outcome(200, {"shift": shift, "orders": SHIFT_ORDERS[shift]}, {"shift": shift})
                case ("GET", ["api", "nicu", "checkpoint", shift]):
                    _, cps = self._read_snapshot(conn)
                    if shift not in cps:
                        return Outcome(404, {"error": f"checkpoint_not_found:{shift}"})
                    return Outcome(200, cps[shift].to_wire(), {"shift": shift})
                case ("POST", ["api", "nicu", "handoff"]):
                    return self._handle_handoff(conn, body or {})
                case ("POST", ["api", "nicu", "close"]):
                    return self._handle_close(conn, body or {})
                case _:
                    return Outcome(404, {"error": "not_found"})
        finally:
            conn.close()

    def wsgi_app(self, environ: dict[str, Any], start_response: Any) -> list[bytes]:
        method = environ.get("REQUEST_METHOD", "GET").upper()
        path = environ.get("PATH_INFO", "/")

        body: dict[str, Any] | None = None
        valid_json = True
        if method == "POST":
            raw_len = int(environ.get("CONTENT_LENGTH") or 0)
            raw_bytes = environ["wsgi.input"].read(raw_len) if raw_len > 0 else b""
            try:
                decoded = json.loads(raw_bytes.decode("utf-8"))
                if isinstance(decoded, dict):
                    body = decoded
                else:
                    valid_json = False
            except Exception:
                valid_json = False

        with self._guard:
            outcome = self._route_request(method, path, body, valid_json)
            self._append_audit(method, path, outcome)

        wire = json.dumps(outcome.payload, indent=2).encode("utf-8")
        phrase = HTTPStatus(outcome.code).phrase
        start_response(
            f"{outcome.code} {phrase}",
            [("Content-Type", "application/json"), ("Content-Length", str(len(wire)))],
        )
        return [wire]


class ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class QuietWSGIHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser(description="NICU Ventilator 3-Shift Continuity Daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8979)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/nicu_shift/nicu_shift.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    opts = parser.parse_args()

    engine = NicuContinuityEngine(opts.db, opts.log_dir, opts.workspace)
    srv = ThreadedWSGIServer((opts.host, opts.port), QuietWSGIHandler)
    srv.set_app(engine.wsgi_app)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
