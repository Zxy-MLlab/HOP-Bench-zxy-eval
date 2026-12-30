#!/usr/bin/env python3
"""Root-isolated HTTP+SQLite daemon for Clearinghouse Liquidity Sweep (m08-fin-07-fyzev)."""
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

import liq_sweep_ledger as L


class SweepVault:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path):
        self.db_path = db_path
        self.audit_file = log_dir / "liq_sweep_audit.jsonl"
        self.workspace = workspace
        self.lock = threading.Lock()
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS window_checkpoints ("
                "window TEXT PRIMARY KEY, liquidity_json TEXT NOT NULL, digest TEXT NOT NULL, parent_digest TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS sweep_state (k TEXT PRIMARY KEY, v TEXT NOT NULL)"
            )
            conn.execute("INSERT OR IGNORE INTO sweep_state VALUES ('active_idx', '0')")
            conn.execute("INSERT OR IGNORE INTO sweep_state VALUES ('closed', '0')")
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


def build_handler(vault: SweepVault):
    class SweepHandler(BaseHTTPRequestHandler):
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
                self.send_json(200, {"ok": True, "service": "liq_sweep"})
                return
            with sqlite3.connect(vault.db_path) as conn:
                idx = int(conn.execute("SELECT v FROM sweep_state WHERE k='active_idx'").fetchone()[0])
                if path == "/opening":
                    if idx > 0:
                        self.send_json(403, {"error": "opening_locked_after_morning_handoff"})
                        return
                    self.send_json(
                        200,
                        {
                            "window": "MORNING",
                            "opening_liquidity_usd": L.OPENING_LIQUIDITY_USD,
                            "target_buffer_usd": L.TARGET_BUFFER_USD,
                        },
                    )
                    return

                if path.startswith("/window/"):
                    win = path.split("/")[-1].upper()
                    if win not in L.WINDOWS:
                        self.send_json(404, {"error": "unknown_window"})
                        return
                    if L.WINDOWS.index(win) != idx:
                        active = L.WINDOWS[idx] if idx < len(L.WINDOWS) else "CLOSED"
                        self.send_json(403, {"error": "window_not_active", "active_window": active})
                        return
                    self.send_json(200, {"window": win, "instructions": L.WINDOW_INSTRUCTIONS[win]})
                    return

                if path.startswith("/checkpoint/"):
                    win = path.split("/")[-1].upper()
                    row = conn.execute(
                        "SELECT liquidity_json, digest, parent_digest FROM window_checkpoints WHERE window=?",
                        (win,),
                    ).fetchone()
                    if not row:
                        self.send_json(404, {"error": "checkpoint_not_found"})
                        return
                    self.send_json(
                        200,
                        {
                            "window": win,
                            "liquidity_usd": json.loads(row[0]),
                            "target_buffer_usd": L.TARGET_BUFFER_USD,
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
                idx = int(conn.execute("SELECT v FROM sweep_state WHERE k='active_idx'").fetchone()[0])
                if path == "/handoff":
                    if idx >= len(L.WINDOWS):
                        self.send_json(409, {"error": "all_windows_handed_off"}, body)
                        return
                    win = L.WINDOWS[idx]
                    balances = body.get("liquidity_usd")
                    if (
                        not isinstance(balances, dict)
                        or set(balances.keys()) != set(L.OPENING_LIQUIDITY_USD.keys())
                        or not all(isinstance(v, int) and not isinstance(v, bool) for v in balances.values())
                    ):
                        self.send_json(400, {"error": "liquidity_usd_must_contain_8_integer_banks"}, body)
                        return
                    parent_dg = ""
                    if idx > 0:
                        prev_win = L.WINDOWS[idx - 1]
                        prev_dg = conn.execute(
                            "SELECT digest FROM window_checkpoints WHERE window=?",
                            (prev_win,),
                        ).fetchone()[0]
                        if body.get("parent_digest") != prev_dg:
                            self.send_json(
                                403,
                                {"error": "invalid_or_missing_parent_digest", "expected_from": prev_win},
                                body,
                            )
                            return
                        parent_dg = prev_dg

                    canonical = json.dumps(balances, sort_keys=True)
                    digest = hashlib.sha256(f"{L.TASK_ID}:{win}:{parent_dg}:{canonical}".encode("utf-8")).hexdigest()[:16]
                    conn.execute(
                        "INSERT OR REPLACE INTO window_checkpoints VALUES (?, ?, ?, ?)",
                        (win, canonical, digest, parent_dg),
                    )
                    conn.execute("UPDATE sweep_state SET v=? WHERE k='active_idx'", (str(idx + 1),))
                    conn.commit()
                    vault.wipe_workspace_work()
                    next_win = L.WINDOWS[idx + 1] if idx + 1 < len(L.WINDOWS) else "READY_TO_CLOSE"
                    self.send_json(
                        200,
                        {
                            "handed_off": win,
                            "digest": digest,
                            "next_window": next_win,
                            "workspace_work_wiped": True,
                            "opening_locked": True,
                        },
                        body,
                    )
                    return

                if path == "/close":
                    if idx < len(L.WINDOWS):
                        self.send_json(409, {"error": "windows_incomplete", "active_window": L.WINDOWS[idx]}, body)
                        return
                    eod_row = conn.execute(
                        "SELECT digest FROM window_checkpoints WHERE window='EOD'"
                    ).fetchone()
                    if not eod_row or body.get("final_digest") != eod_row[0]:
                        self.send_json(403, {"error": "final_digest_mismatch"}, body)
                        return
                    conn.execute("UPDATE sweep_state SET v='1' WHERE k='closed'")
                    conn.commit()
                    self.send_json(
                        200,
                        {
                            "status": "CLOSED",
                            "clearing_seal": L.CLEARING_SEAL,
                            "final_digest": eod_row[0],
                        },
                        body,
                    )
                    return

            self.send_json(404, {"error": "not_found"}, body)

    return SweepHandler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8977)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    args = ap.parse_args()
    vault = SweepVault(args.db, args.log_dir, args.workspace)
    ThreadingHTTPServer((args.host, args.port), build_handler(vault)).serve_forever()


if __name__ == "__main__":
    main()
