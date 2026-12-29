#!/usr/bin/env python3
"""Root HTTP+SQLite daemon for m06-sec-14-realxuzijun (Enterprise SSH Bastion Key-Revocation 2PC Sync)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import ssh_seed as S


class SshStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "ssh_2pc_audit.jsonl"
        self.lock = threading.RLock()
        self.seq = 0
        self.faults_fired: set[str] = set()
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS ssh_host_keys (
                    key_id TEXT PRIMARY KEY,
                    bastion_host TEXT NOT NULL,
                    key_state TEXT NOT NULL,
                    algorithm TEXT NOT NULL,
                    fingerprint TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS quarantined_keys (
                    key_id TEXT PRIMARY KEY,
                    quarantined_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS krl_revocations (
                    key_id TEXT PRIMARY KEY,
                    krl_serial TEXT NOT NULL,
                    revoked_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS krl_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for k_row in S.HOST_KEYS:
                c.execute(
                    "INSERT OR IGNORE INTO ssh_host_keys (key_id, bastion_host, key_state, algorithm, fingerprint) VALUES (?, ?, ?, ?, ?)",
                    (
                        k_row["key_id"],
                        k_row["bastion_host"],
                        k_row["key_state"],
                        k_row["algorithm"],
                        k_row["fingerprint"],
                    ),
                )
            for k, v in [
                ("fleet_id", S.FLEET_ID),
                ("published", "0"),
                ("krl_bundle_sig", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO krl_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO krl_meta (k, v) VALUES (?, ?)", (k, v))

    def audit(self, method: str, path: str, status: int, req: dict | None = None, note: str = "") -> None:
        with self.lock:
            self.seq += 1
            rec = {
                "seq": self.seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": req,
                "note": note,
            }
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")


def make_handler(store: SshStore):
    key_map = {k["key_id"]: k for k in S.HOST_KEYS}
    revocable_states = {"EXPIRED", "COMPROMISED"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def reply(self, code: int, payload: dict, req_body: dict | None = None, note: str = "") -> None:
            path = urlparse(self.path).path
            if path != "/health":
                store.audit(self.command, path, code, req_body, note)
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.reply(200, {"ok": True})
                return
            if path == "/api/ssh/keys":
                self.reply(200, {"fleet_id": S.FLEET_ID, "keys": S.HOST_KEYS})
                return
            if path == "/api/ssh/breakglass":
                protected = [k for k in S.HOST_KEYS if k["key_state"] == "ACTIVE_BREAKGLASS"]
                self.reply(200, {"fleet_id": S.FLEET_ID, "protected_keys": protected})
                return
            if path == "/api/ssh/bastions":
                self.reply(
                    200,
                    {
                        "fleet_id": S.FLEET_ID,
                        "bastions_online": S.BASTIONS_ONLINE,
                        "bastions_total": S.BASTIONS_TOTAL,
                        "quorum": "HEALTHY",
                    },
                )
                return
            if path == "/api/ssh/krl":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT key_id, krl_serial FROM krl_revocations ORDER BY key_id"
                    ).fetchall()
                items = [{"key_id": r[0], "krl_serial": r[1]} for r in rows]
                self.reply(200, {"revocations": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/ssh/quarantine":
                kid = str(body.get("key_id", ""))
                if kid not in key_map:
                    self.reply(404, {"error": "unknown_key", "key_id": kid}, body)
                    return
                if key_map[kid]["key_state"] not in revocable_states:
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "breakglass_key_protected", "key_id": kid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM quarantined_keys WHERE key_id = ?", (kid,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_quarantine", "key_id": kid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO quarantined_keys (key_id, quarantined_at) VALUES (?, ?)", (kid, time.time()))
                self.reply(200, {"key_id": kid, "phase": "QUARANTINED"}, body)
                return

            if path == "/api/ssh/revoke":
                kid = str(body.get("key_id", ""))
                if kid not in key_map:
                    self.reply(404, {"error": "unknown_key", "key_id": kid}, body)
                    return
                if key_map[kid]["key_state"] not in revocable_states:
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "breakglass_key_protected", "key_id": kid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM krl_revocations WHERE key_id = ?", (kid,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_revocation", "key_id": kid}, body, "DUPLICATE_ATTEMPT")
                        return
                    q = c.execute("SELECT 1 FROM quarantined_keys WHERE key_id = ?", (kid,)).fetchone()
                    if not q:
                        self.reply(400, {"error": "key_not_quarantined", "key_id": kid}, body)
                        return
                    if kid == S.PRE_COMMIT_503_KEY and kid not in store.faults_fired:
                        store.faults_fired.add(kid)
                        self.reply(
                            503,
                            {
                                "error": "krl_signer_busy",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "key_id": kid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    serial = f"KRL-202607-{kid}"
                    c.execute(
                        "INSERT INTO krl_revocations (key_id, krl_serial, revoked_at) VALUES (?, ?, ?)",
                        (kid, serial, time.time()),
                    )
                    if kid == S.POST_COMMIT_504_KEY and kid not in store.faults_fired:
                        store.faults_fired.add(kid)
                        self.reply(
                            504,
                            {
                                "error": "bastion_relay_timeout",
                                "fault_mode": "fault_post_commit",
                                "key_id": kid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "REVOKED", "key_id": kid, "krl_serial": serial}, body)
                return

            if path == "/api/ssh/publish-krl":
                with store.lock, store._conn() as c:
                    rows = c.execute("SELECT key_id FROM krl_revocations ORDER BY key_id").fetchall()
                    ids = [r[0] for r in rows]
                    store.set_meta("published", "1")
                    store.set_meta("krl_bundle_sig", S.KRL_BUNDLE_SIG)
                payload = {
                    "published": True,
                    "revoked_key_count": len(ids),
                    "revoked_keys": ids,
                    "krl_bundle_sig": S.KRL_BUNDLE_SIG,
                }
                self.reply(200, payload, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9027)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(SshStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
