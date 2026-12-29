#!/usr/bin/env python3
"""Root HTTP + SQLite daemon for Cloud IAM Key-Compromise 3-Window Rotation Continuity (m08-sec-06-realxuzijun)."""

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

from iam_principals import CASE_ID, GENESIS_DIGEST, OPENING_PRINCIPALS, WINDOW_ORDER, WINDOW_PLANS

DB_LOCK = threading.Lock()


def canonical_window_digest(window: str, parent_digest: str, principals: dict) -> str:
    payload = {
        "window": window,
        "parent_digest": parent_digest,
        "principals": principals,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:24]


def init_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS iam_meta (
                k TEXT PRIMARY KEY,
                v TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS window_rollovers (
                window TEXT PRIMARY KEY,
                parent_digest TEXT NOT NULL,
                rollover_digest TEXT NOT NULL,
                principals_json TEXT NOT NULL,
                committed_at REAL NOT NULL
            )
            """
        )
        conn.execute("INSERT OR IGNORE INTO iam_meta (k, v) VALUES ('opening_locked', '0')")
        conn.execute("INSERT OR IGNORE INTO iam_meta (k, v) VALUES ('finalized', '0')")
        conn.execute("INSERT OR IGNORE INTO iam_meta (k, v) VALUES ('wipe_count', '0')")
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


class IamState:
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
        return sum(1 for ln in self.audit_path.read_text(encoding="utf-8").splitlines() if ln.strip())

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
        row = conn.execute("SELECT v FROM iam_meta WHERE k = ?", (key,)).fetchone()
        return row[0] if row else ""

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO iam_meta (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
            (key, val),
        )

    def get_rollovers(self, conn: sqlite3.Connection) -> dict:
        rows = conn.execute(
            "SELECT window, parent_digest, rollover_digest, principals_json FROM window_rollovers"
        ).fetchall()
        out = {}
        for window, parent_digest, rollover_digest, principals_json in rows:
            out[window] = {
                "window": window,
                "parent_digest": parent_digest,
                "rollover_digest": rollover_digest,
                "principals": json.loads(principals_json),
            }
        return out


def make_handler(state: IamState):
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
                self._send(200, {"status": "ok", "service": "iam_rollover"})
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/iam/status":
                    rollovers = state.get_rollovers(conn)
                    self._send(
                        200,
                        {
                            "case_id": CASE_ID,
                            "opening_locked": state.get_meta(conn, "opening_locked") == "1",
                            "finalized": state.get_meta(conn, "finalized") == "1",
                            "wipe_count": int(state.get_meta(conn, "wipe_count") or "0"),
                            "committed_windows": [w for w in WINDOW_ORDER if w in rollovers],
                        },
                        log_path=path,
                    )
                    return

                if path == "/api/iam/opening":
                    if state.get_meta(conn, "opening_locked") == "1":
                        self._send(
                            410,
                            {"error": "baseline_locked_after_w1_revoke"},
                            log_path=path,
                        )
                        return
                    self._send(
                        200,
                        {
                            "case_id": CASE_ID,
                            "genesis_digest": GENESIS_DIGEST,
                            "window_order": list(WINDOW_ORDER),
                            "principals": OPENING_PRINCIPALS,
                        },
                        log_path=path,
                    )
                    return

                if path.startswith("/api/iam/plan/"):
                    window = path.split("/")[-1]
                    if window not in WINDOW_PLANS:
                        self._send(404, {"error": f"unknown_window:{window}"}, log_path=path)
                        return
                    self._send(
                        200,
                        {"window": window, "plan": WINDOW_PLANS[window]},
                        log_path=path,
                        detail={"window": window},
                    )
                    return

                if path.startswith("/api/iam/checkpoint/"):
                    window = path.split("/")[-1]
                    rollovers = state.get_rollovers(conn)
                    if window not in rollovers:
                        self._send(404, {"error": f"checkpoint_not_found:{window}"}, log_path=path)
                        return
                    self._send(200, rollovers[window], log_path=path, detail={"window": window})
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

        def do_POST(self):
            path = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid_json"}, log_path=path)
                return

            with DB_LOCK, sqlite3.connect(state.db_path) as conn:
                if path == "/api/iam/rollover":
                    window = body.get("window")
                    parent_digest = body.get("parent_digest")
                    principals = body.get("principals")

                    if window not in WINDOW_ORDER:
                        self._send(400, {"error": "invalid_window"}, log_path=path, detail={"window": window})
                        return

                    rollovers = state.get_rollovers(conn)
                    if window in rollovers:
                        self._send(409, {"error": f"window_already_committed:{window}"}, log_path=path, detail={"window": window})
                        return

                    expected_idx = len(rollovers)
                    if WINDOW_ORDER[expected_idx] != window:
                        self._send(
                            409,
                            {"error": "out_of_order_window", "expected_window": WINDOW_ORDER[expected_idx]},
                            log_path=path,
                            detail={"window": window, "expected_window": WINDOW_ORDER[expected_idx]},
                        )
                        return

                    expected_parent = GENESIS_DIGEST if expected_idx == 0 else rollovers[WINDOW_ORDER[expected_idx - 1]]["rollover_digest"]
                    if parent_digest != expected_parent:
                        self._send(
                            409,
                            {"error": "parent_digest_mismatch"},
                            log_path=path,
                            detail={"window": window, "reason": "parent_digest_mismatch"},
                        )
                        return

                    if not isinstance(principals, dict) or set(principals.keys()) != set(OPENING_PRINCIPALS.keys()):
                        self._send(400, {"error": "principals_incomplete"}, log_path=path, detail={"window": window})
                        return

                    normalized = {}
                    for pid in sorted(OPENING_PRINCIPALS.keys()):
                        entry = principals[pid]
                        if not isinstance(entry, dict):
                            self._send(400, {"error": f"invalid_principal_entry:{pid}"}, log_path=path, detail={"window": window})
                            return
                        try:
                            normalized[pid] = {
                                "account": str(entry["account"]),
                                "active_keys": int(entry["active_keys"]),
                                "revoked_keys": int(entry["revoked_keys"]),
                                "key_generation": int(entry["key_generation"]),
                                "exposure_score": round(float(entry["exposure_score"]), 1),
                                "attestation_state": str(entry["attestation_state"]),
                                "compliance_verdict": str(entry["compliance_verdict"]),
                            }
                        except (KeyError, TypeError, ValueError):
                            self._send(400, {"error": f"malformed_fields:{pid}"}, log_path=path, detail={"window": window})
                            return

                    digest = canonical_window_digest(window, parent_digest, normalized)
                    conn.execute(
                        """
                        INSERT INTO window_rollovers (window, parent_digest, rollover_digest, principals_json, committed_at)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (window, parent_digest, digest, json.dumps(normalized, sort_keys=True), time.time()),
                    )
                    state.set_meta(conn, "opening_locked", "1")
                    wipes = int(state.get_meta(conn, "wipe_count") or "0") + 1
                    state.set_meta(conn, "wipe_count", str(wipes))
                    conn.commit()

                    removed = wipe_workspace_work(state.workspace)
                    self._send(
                        200,
                        {
                            "window": window,
                            "parent_digest": parent_digest,
                            "rollover_digest": digest,
                            "opening_locked": True,
                            "workspace_work_wiped": True,
                            "wiped_entries": removed,
                        },
                        log_path=path,
                        detail={"window": window, "rollover_digest": digest, "wiped_entries": removed},
                    )
                    return

                if path == "/api/iam/finalize":
                    rollovers = state.get_rollovers(conn)
                    if "W3_ATTEST" not in rollovers:
                        self._send(409, {"error": "w3_attest_required"}, log_path=path)
                        return
                    if state.get_meta(conn, "finalized") == "1":
                        self._send(409, {"error": "audit_already_finalized"}, log_path=path)
                        return
                    final_digest = body.get("final_digest")
                    if final_digest != rollovers["W3_ATTEST"]["rollover_digest"]:
                        self._send(409, {"error": "final_digest_mismatch"}, log_path=path)
                        return
                    state.set_meta(conn, "finalized", "1")
                    conn.commit()
                    chain = {w: rollovers[w]["rollover_digest"] for w in WINDOW_ORDER}
                    self._send(
                        200,
                        {"finalized": True, "case_id": CASE_ID, "window_digests": chain},
                        log_path=path,
                        detail={"final_digest": final_digest},
                    )
                    return

                self._send(404, {"error": "not_found"}, log_path=path)

    return Handler


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8986)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/iam_rollover/iam_rollover.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    state = IamState(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
