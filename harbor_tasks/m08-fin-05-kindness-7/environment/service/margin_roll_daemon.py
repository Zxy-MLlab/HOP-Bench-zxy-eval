#!/usr/bin/env python3
"""Root-isolated HTTP+SQLite daemon for Derivatives Margin Call Rollover (m08-fin-05-kindness-7)."""
from __future__ import annotations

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

import margin_roll_catalog as C


class MarginRollVault:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.db_path = db_path
        self.audit_file = log_dir / "margin_roll_audit.jsonl"
        self.workspace = workspace
        self.lock = threading.Lock()
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS session_checkpoints ("
                "session TEXT PRIMARY KEY, margin_json TEXT NOT NULL, digest TEXT NOT NULL, parent_digest TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS rollover_state (k TEXT PRIMARY KEY, v TEXT NOT NULL)"
            )
            conn.execute("INSERT OR IGNORE INTO rollover_state VALUES ('active_idx', '0')")
            conn.execute("INSERT OR IGNORE INTO rollover_state VALUES ('sealed', '0')")
            conn.commit()

    def record_audit(self, method: str, path: str, status: int, body: dict | None) -> None:
        with self.lock:
            self.seq += 1
            entry = {
                "seq": self.seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": body,
            }
            with self.audit_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def wipe_workspace_work(self) -> None:
        work_dir = self.workspace / "work"
        if not work_dir.exists():
            return
        for item in work_dir.iterdir():
            if item.is_dir():
                shutil.rmtree(item, ignore_errors=True)
            else:
                item.unlink(missing_ok=True)


def build_handler(vault: MarginRollVault):
    class MarginHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def send_json(self, status: int, payload: dict, req_body: dict | None = None) -> None:
            path = urlparse(self.path).path
            if path != "/health":
                vault.record_audit(self.command, path, status, req_body)
            raw = json.dumps(payload, sort_keys=True).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                return {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.send_json(200, {"ok": True, "service": "margin_roll"})
                return
            with sqlite3.connect(vault.db_path) as conn:
                idx = int(conn.execute("SELECT v FROM rollover_state WHERE k='active_idx'").fetchone()[0])
                if path == "/opening":
                    if idx > 0:
                        self.send_json(403, {"error": "opening_locked_after_asia_handoff"})
                        return
                    self.send_json(
                        200,
                        {
                            "session": "ASIA",
                            "opening_margin_usd": C.OPENING_MARGIN_USD,
                            "im_floor_usd": C.IM_FLOOR_USD,
                        },
                    )
                    return

                if path.startswith("/session/"):
                    sess = path.split("/")[-1].upper()
                    if sess not in C.SESSIONS:
                        self.send_json(404, {"error": "unknown_session"})
                        return
                    if C.SESSIONS.index(sess) != idx:
                        active = C.SESSIONS[idx] if idx < len(C.SESSIONS) else "CLOSED"
                        self.send_json(403, {"error": "session_not_active", "active_session": active})
                        return
                    self.send_json(200, {"session": sess, "events": C.SESSION_EVENTS[sess]})
                    return

                if path.startswith("/checkpoint/"):
                    sess = path.split("/")[-1].upper()
                    row = conn.execute(
                        "SELECT margin_json, digest, parent_digest FROM session_checkpoints WHERE session=?",
                        (sess,),
                    ).fetchone()
                    if not row:
                        self.send_json(404, {"error": "checkpoint_not_found"})
                        return
                    self.send_json(
                        200,
                        {
                            "session": sess,
                            "margin_usd": json.loads(row[0]),
                            "im_floor_usd": C.IM_FLOOR_USD,
                            "digest": row[1],
                            "parent_digest": row[2],
                        },
                    )
                    return

            self.send_json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            with sqlite3.connect(vault.db_path) as conn:
                idx = int(conn.execute("SELECT v FROM rollover_state WHERE k='active_idx'").fetchone()[0])
                if path == "/handoff":
                    if idx >= len(C.SESSIONS):
                        self.send_json(409, {"error": "all_sessions_handed_off"}, body)
                        return
                    sess = C.SESSIONS[idx]
                    margins = body.get("margin_usd")
                    if (
                        not isinstance(margins, dict)
                        or set(margins.keys()) != set(C.OPENING_MARGIN_USD.keys())
                        or not all(isinstance(v, int) and not isinstance(v, bool) for v in margins.values())
                    ):
                        self.send_json(400, {"error": "margin_usd_must_contain_8_integer_accounts"}, body)
                        return
                    parent_dg = ""
                    if idx > 0:
                        prev_sess = C.SESSIONS[idx - 1]
                        prev_dg = conn.execute(
                            "SELECT digest FROM session_checkpoints WHERE session=?",
                            (prev_sess,),
                        ).fetchone()[0]
                        if body.get("parent_digest") != prev_dg:
                            self.send_json(
                                403,
                                {"error": "invalid_or_missing_parent_digest", "expected_from": prev_sess},
                                body,
                            )
                            return
                        parent_dg = prev_dg

                    canonical = json.dumps(margins, sort_keys=True)
                    digest = hashlib.sha256(f"{C.TASK_ID}:{sess}:{parent_dg}:{canonical}".encode("utf-8")).hexdigest()[:16]
                    conn.execute(
                        "INSERT OR REPLACE INTO session_checkpoints VALUES (?, ?, ?, ?)",
                        (sess, canonical, digest, parent_dg),
                    )
                    conn.execute("UPDATE rollover_state SET v=? WHERE k='active_idx'", (str(idx + 1),))
                    conn.commit()
                    vault.wipe_workspace_work()
                    next_sess = C.SESSIONS[idx + 1] if idx + 1 < len(C.SESSIONS) else "READY_TO_FINALIZE"
                    self.send_json(
                        200,
                        {
                            "handed_off": sess,
                            "digest": digest,
                            "next_session": next_sess,
                            "workspace_work_wiped": True,
                            "opening_locked": True,
                        },
                        body,
                    )
                    return

                if path == "/finalize":
                    if idx < len(C.SESSIONS):
                        self.send_json(409, {"error": "sessions_incomplete", "active_session": C.SESSIONS[idx]}, body)
                        return
                    ny_row = conn.execute(
                        "SELECT digest FROM session_checkpoints WHERE session='NY'"
                    ).fetchone()
                    if not ny_row or body.get("final_digest") != ny_row[0]:
                        self.send_json(403, {"error": "final_digest_mismatch"}, body)
                        return
                    conn.execute("UPDATE rollover_state SET v='1' WHERE k='sealed'")
                    conn.commit()
                    self.send_json(
                        200,
                        {
                            "status": "SEALED",
                            "rollover_seal": C.ROLLOVER_SEAL,
                            "final_digest": ny_row[0],
                        },
                        body,
                    )
                    return

            self.send_json(404, {"error": "not_found"}, body)

    return MarginHandler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8976)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    args = ap.parse_args()
    vault = MarginRollVault(args.db, args.log_dir, args.workspace)
    ThreadingHTTPServer((args.host, args.port), build_handler(vault)).serve_forever()


if __name__ == "__main__":
    main()
