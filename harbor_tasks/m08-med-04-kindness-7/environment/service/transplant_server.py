#!/usr/bin/env python3
"""HTTP + SQLite service for Organ Transplant Cold-Ischemia 3-Team Handoff (m08-med-04-kindness-7)."""

import argparse
import hashlib
import json
import shutil
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from transplant_data import GENESIS_DIGEST, OPENING_ALLOCATIONS, TEAM_EVENTS, TEAM_ORDER

DB_LOCK = threading.Lock()


def canonical_digest(team: str, parent_digest: str, allocations: dict) -> str:
    payload = {
        "team": team,
        "parent_digest": parent_digest,
        "allocations": allocations,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS session_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS team_handoffs (
                team TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                handoff_digest TEXT NOT NULL,
                allocations_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT OR IGNORE INTO session_meta (k, v) VALUES ('opening_locked', '0')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO session_meta (k, v) VALUES ('finalized', '0')"
        )
        conn.execute(
            "INSERT OR IGNORE INTO session_meta (k, v) VALUES ('wipe_count', '0')"
        )
        conn.commit()


def wipe_workspace_work(workspace: Path) -> int:
    work_dir = workspace / "work"
    work_dir.mkdir(parents=True, exist_ok=True)
    removed = 0
    for child in list(work_dir.iterdir()):
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
        removed += 1
    return removed


class TransplantState:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.db_path = db_path
        self.log_dir = log_dir
        self.workspace = workspace
        self.audit_path = log_dir / "audit.jsonl"
        self.log_dir.mkdir(parents=True, exist_ok=True)
        init_db(self.db_path)
        self._seq = self._load_seq()

    def _load_seq(self) -> int:
        if not self.audit_path.exists():
            return 0
        lines = [ln for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        return len(lines)

    def log_event(self, method: str, path: str, status: int, detail: dict | None = None) -> None:
        self._seq += 1
        rec = {
            "seq": self._seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "detail": detail or {},
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    def get_meta(self, conn: sqlite3.Connection, key: str) -> str:
        row = conn.execute("SELECT v FROM session_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO session_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def get_handoffs(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT team, parent_digest, handoff_digest, allocations_json FROM team_handoffs"
        ).fetchall()
        out = {}
        for team, parent_digest, handoff_digest, alloc_json in rows:
            out[team] = {
                "team": team,
                "parent_digest": parent_digest,
                "handoff_digest": handoff_digest,
                "allocations": json.loads(alloc_json),
            }
        return out


def make_handler(state: TransplantState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def _send(self, status: int, body: dict, log_path: str | None = None, detail: dict | None = None):
            raw = json.dumps(body, indent=2).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            if log_path is not None:
                state.log_event(self.command, log_path, status, detail)

        def _read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b""
            try:
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else None
            except Exception:
                return None

        def do_GET(self):
            path = urlparse(self.path).path
            if path == "/health":
                self._send(200, {"status": "ok", "service": "transplant_ho"})
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/transplant/status":
                    hfs = state.get_handoffs(conn)
                    self._send(
                        200,
                        {
                            "opening_locked": state.get_meta(conn, "opening_locked") == "1",
                            "finalized": state.get_meta(conn, "finalized") == "1",
                            "wipe_count": int(state.get_meta(conn, "wipe_count") or "0"),
                            "committed_teams": [t for t in TEAM_ORDER if t in hfs],
                        },
                        log_path=path,
                    )
                    return

                if path == "/api/transplant/opening":
                    if state.get_meta(conn, "opening_locked") == "1":
                        self._send(
                            410,
                            {"error": "opening_locked_after_procurement_handoff"},
                            log_path=path,
                        )
                        return
                    self._send(
                        200,
                        {
                            "genesis_digest": GENESIS_DIGEST,
                            "team_order": list(TEAM_ORDER),
                            "allocations": OPENING_ALLOCATIONS,
                        },
                        log_path=path,
                    )
                    return

                if path.startswith("/api/transplant/events/"):
                    team = path.split("/")[-1]
                    if team not in TEAM_EVENTS:
                        self._send(404, {"error": f"unknown_team:{team}"}, log_path=path)
                        return
                    self._send(
                        200,
                        {"team": team, "events": TEAM_EVENTS[team]},
                        log_path=path,
                        detail={"team": team},
                    )
                    return

                if path.startswith("/api/transplant/checkpoint/"):
                    team = path.split("/")[-1]
                    hfs = state.get_handoffs(conn)
                    if team not in hfs:
                        self._send(404, {"error": f"checkpoint_not_found:{team}"}, log_path=path)
                        return
                    self._send(200, hfs[team], log_path=path, detail={"team": team})
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid_json"}, log_path=path)
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/transplant/handoff":
                    team = body.get("team")
                    parent_digest = body.get("parent_digest")
                    allocations = body.get("allocations")

                    if team not in TEAM_ORDER:
                        self._send(400, {"error": "invalid_team"}, log_path=path, detail={"team": team})
                        return
                    hfs = state.get_handoffs(conn)
                    if team in hfs:
                        self._send(409, {"error": f"team_already_committed:{team}"}, log_path=path, detail={"team": team})
                        return

                    expected_idx = len(hfs)
                    if TEAM_ORDER[expected_idx] != team:
                        self._send(
                            409,
                            {"error": "out_of_order_team", "expected_team": TEAM_ORDER[expected_idx]},
                            log_path=path,
                            detail={"team": team, "expected_team": TEAM_ORDER[expected_idx]},
                        )
                        return

                    expected_parent = GENESIS_DIGEST if expected_idx == 0 else hfs[TEAM_ORDER[expected_idx - 1]]["handoff_digest"]
                    if parent_digest != expected_parent:
                        self._send(
                            409,
                            {"error": "parent_digest_mismatch"},
                            log_path=path,
                            detail={"team": team, "reason": "parent_digest_mismatch"},
                        )
                        return

                    if not isinstance(allocations, dict) or set(allocations.keys()) != set(OPENING_ALLOCATIONS.keys()):
                        self._send(400, {"error": "allocations_incomplete"}, log_path=path, detail={"team": team})
                        return

                    normalized = {}
                    for oid in sorted(OPENING_ALLOCATIONS.keys()):
                        entry = allocations[oid]
                        if not isinstance(entry, dict):
                            self._send(400, {"error": f"invalid_entry:{oid}"}, log_path=path, detail={"team": team})
                            return
                        try:
                            normalized[oid] = {
                                "cit_min": int(entry["cit_min"]),
                                "temp_c": round(float(entry["temp_c"]), 1),
                                "viability": int(entry["viability"]),
                                "status": str(entry["status"]),
                            }
                        except (KeyError, TypeError, ValueError):
                            self._send(400, {"error": f"malformed_fields:{oid}"}, log_path=path, detail={"team": team})
                            return

                    digest = canonical_digest(team, parent_digest, normalized)
                    conn.execute(
                        """
                        INSERT INTO team_handoffs (team, parent_digest, handoff_digest, allocations_json, committed_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (team, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
                    )
                    state.set_meta(conn, "opening_locked", "1")
                    wipes = int(state.get_meta(conn, "wipe_count") or "0") + 1
                    state.set_meta(conn, "wipe_count", str(wipes))
                    conn.commit()

                    removed = wipe_workspace_work(state.workspace)
                    self._send(
                        200,
                        {
                            "team": team,
                            "parent_digest": parent_digest,
                            "handoff_digest": digest,
                            "opening_locked": True,
                            "workspace_work_wiped": True,
                            "wiped_entries": removed,
                        },
                        log_path=path,
                        detail={"team": team, "handoff_digest": digest, "wiped_entries": removed},
                    )
                    return

                if path == "/api/transplant/finalize":
                    hfs = state.get_handoffs(conn)
                    if "IMPLANT" not in hfs:
                        self._send(409, {"error": "implant_handoff_required"}, log_path=path)
                        return
                    if state.get_meta(conn, "finalized") == "1":
                        self._send(409, {"error": "already_finalized"}, log_path=path)
                        return
                    final_digest = body.get("final_handoff_digest")
                    if final_digest != hfs["IMPLANT"]["handoff_digest"]:
                        self._send(409, {"error": "final_digest_mismatch"}, log_path=path)
                        return
                    state.set_meta(conn, "finalized", "1")
                    conn.commit()
                    chain = {t: hfs[t]["handoff_digest"] for t in TEAM_ORDER}
                    self._send(
                        200,
                        {"finalized": True, "chain_digests": chain},
                        log_path=path,
                        detail={"final_handoff_digest": final_digest},
                    )
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8978)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/transplant_ho/transplant.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    state = TransplantState(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
