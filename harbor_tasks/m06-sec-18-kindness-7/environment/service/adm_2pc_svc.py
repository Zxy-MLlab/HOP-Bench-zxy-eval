#!/usr/bin/env python3
"""Root 2PC daemon for m06-sec-18-kindness-7 (Container Runtime Admission-Policy Push Recovery)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import adm_seed as S


class AdmStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "adm_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS cluster_policies (
                    policy_id TEXT PRIMARY KEY,
                    policy_name TEXT NOT NULL,
                    validation_status TEXT NOT NULL,
                    rule_count INTEGER NOT NULL,
                    namespace_scope TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS prepared_policies (
                    policy_id TEXT PRIMARY KEY,
                    prepared_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pushed_policies (
                    policy_id TEXT PRIMARY KEY,
                    revision_hash TEXT NOT NULL,
                    rule_count INTEGER NOT NULL,
                    pushed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rollout_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for pol in S.POLICIES:
                c.execute(
                    "INSERT OR IGNORE INTO cluster_policies (policy_id, policy_name, validation_status, rule_count, namespace_scope) VALUES (?, ?, ?, ?, ?)",
                    (pol["policy_id"], pol["policy_name"], pol["validation_status"], pol["rule_count"], pol["namespace_scope"]),
                )
            for k, v in [
                ("cluster_mesh", S.CLUSTER_MESH),
                ("locked", "0"),
                ("rollout_lock_token", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO rollout_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: AdmStore):
    pol_map = {p["policy_id"]: p for p in S.POLICIES}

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
            if path == "/api/adm/policies":
                self.reply(200, {"cluster_mesh": S.CLUSTER_MESH, "rollout_id": S.ROLLOUT_ID, "policies": S.POLICIES})
                return
            if path == "/api/adm/webhook-health":
                self.reply(200, {"webhooks_ready": 3, "webhooks_desired": 3, "quorum": "HEALTHY"})
                return
            if path == "/api/adm/schema-version":
                self.reply(200, {"admission_api": "admissionregistration.k8s.io/v1", "cel_runtime": "1.31"})
                return
            if path == "/api/adm/dry-run-lint":
                self.reply(200, {"valid_count": 6, "syntax_invalid_ids": ["POL-03", "POL-07"]})
                return
            if path == "/api/adm/push-ledger":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT policy_id, revision_hash, rule_count FROM pushed_policies ORDER BY policy_id"
                    ).fetchall()
                items = [{"policy_id": r[0], "revision_hash": r[1], "rule_count": r[2]} for r in rows]
                self.reply(200, {"pushed": items})
                return
            if path == "/api/adm/enforcement-status":
                with store.lock, store._conn() as c:
                    rows = c.execute("SELECT policy_id, rule_count FROM pushed_policies ORDER BY policy_id").fetchall()
                self.reply(
                    200,
                    {
                        "enforced_policies": [r[0] for r in rows],
                        "enforced_rule_count": sum(int(r[1]) for r in rows),
                        "webhook_sync": "IN_SYNC" if len(rows) == 6 else "PARTIAL",
                    },
                )
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/adm/prepare":
                pid = str(body.get("policy_id", ""))
                if pid not in pol_map:
                    self.reply(404, {"error": "unknown_policy", "policy_id": pid}, body)
                    return
                if pol_map[pid]["validation_status"] != "STAGED_VALID":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "syntax_invalid_policy", "policy_id": pid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM prepared_policies WHERE policy_id = ?", (pid,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_prepare", "policy_id": pid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO prepared_policies (policy_id, prepared_at) VALUES (?, ?)", (pid, time.time()))
                self.reply(200, {"policy_id": pid, "phase": "PREPARED"}, body)
                return

            if path == "/api/adm/push":
                pid = str(body.get("policy_id", ""))
                if pid not in pol_map:
                    self.reply(404, {"error": "unknown_policy", "policy_id": pid}, body)
                    return
                if pol_map[pid]["validation_status"] != "STAGED_VALID":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "syntax_invalid_policy", "policy_id": pid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM pushed_policies WHERE policy_id = ?", (pid,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_policy_push", "policy_id": pid}, body, "DUPLICATE_ATTEMPT")
                        return
                    prep = c.execute("SELECT 1 FROM prepared_policies WHERE policy_id = ?", (pid,)).fetchone()
                    if not prep:
                        self.reply(400, {"error": "policy_not_prepared", "policy_id": pid}, body)
                        return
                    if pid == S.PRE_COMMIT_503_POLICY and pid not in store.faults_fired:
                        store.faults_fired.add(pid)
                        self.reply(
                            503,
                            {
                                "error": "admission_controller_reloading",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "policy_id": pid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    rev = f"ADM-REV-{pid}-R18"
                    rules = int(pol_map[pid]["rule_count"])
                    c.execute(
                        "INSERT INTO pushed_policies (policy_id, revision_hash, rule_count, pushed_at) VALUES (?, ?, ?, ?)",
                        (pid, rev, rules, time.time()),
                    )
                    if pid == S.POST_COMMIT_504_POLICY and pid not in store.faults_fired:
                        store.faults_fired.add(pid)
                        self.reply(
                            504,
                            {
                                "error": "apiserver_webhook_timeout",
                                "fault_mode": "fault_post_commit",
                                "policy_id": pid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "PUSHED", "policy_id": pid, "revision_hash": rev, "rule_count": rules}, body)
                return

            if path == "/api/adm/lock-rollout":
                with store.lock, store._conn() as c:
                    rows = c.execute("SELECT policy_id, rule_count FROM pushed_policies ORDER BY policy_id").fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("locked", "1")
                    store.set_meta("rollout_lock_token", S.ROLLOUT_LOCK_TOKEN)
                self.reply(
                    200,
                    {
                        "locked": True,
                        "pushed_count": len(ids),
                        "pushed_policies": ids,
                        "total_rules_enforced": tot,
                        "rollout_lock_token": S.ROLLOUT_LOCK_TOKEN,
                    },
                    body,
                )
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9031)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(AdmStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
