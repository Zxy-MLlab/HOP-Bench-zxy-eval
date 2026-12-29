#!/usr/bin/env python3
"""HTTP+SQLite 2PC service for m06-sec-03-felix-robot (Cloud WAF IP-Blocklist 2PC Propagation Recovery)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import waf_seed as S


class WafStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "waf_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS cidr_candidates (
                    rule_id TEXT PRIMARY KEY,
                    cidr TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    host_count INTEGER NOT NULL,
                    asn TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS staged_rules (
                    rule_id TEXT PRIMARY KEY,
                    staged_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS active_blocklist (
                    rule_id TEXT PRIMARY KEY,
                    edge_rev TEXT NOT NULL,
                    host_count INTEGER NOT NULL,
                    propagated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS snapshot_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for r in S.CANDIDATES:
                c.execute(
                    "INSERT OR IGNORE INTO cidr_candidates (rule_id, cidr, verdict, host_count, asn) VALUES (?, ?, ?, ?, ?)",
                    (r["rule_id"], r["cidr"], r["verdict"], r["host_count"], r["asn"]),
                )
            for k, v in [
                ("policy_set", S.POLICY_SET),
                ("committed", "0"),
                ("waf_snapshot_digest", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO snapshot_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO snapshot_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: WafStore):
    rule_map = {r["rule_id"]: r for r in S.CANDIDATES}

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
            if path == "/api/waf/candidates":
                self.reply(200, {"policy_set": S.POLICY_SET, "candidates": S.CANDIDATES})
                return
            if path == "/api/waf/partner-allowlist":
                partners = [r for r in S.CANDIDATES if r["verdict"] == "WHITELISTED_PARTNER"]
                self.reply(200, {"policy_set": S.POLICY_SET, "protected_partners": partners})
                return
            if path == "/api/waf/pop-quorum":
                self.reply(
                    200,
                    {
                        "policy_set": S.POLICY_SET,
                        "quorum_required": S.POP_QUORUM_REQUIRED,
                        "quorum_healthy": S.POP_QUORUM_HEALTHY,
                        "status": "HEALTHY",
                    },
                )
                return
            if path == "/api/waf/active-rules":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT rule_id, edge_rev, host_count FROM active_blocklist ORDER BY rule_id"
                    ).fetchall()
                items = [{"rule_id": r[0], "edge_rev": r[1], "host_count": r[2]} for r in rows]
                self.reply(200, {"active_rules": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/waf/stage-rule":
                rid = str(body.get("rule_id", ""))
                if rid not in rule_map:
                    self.reply(404, {"error": "unknown_rule", "rule_id": rid}, body)
                    return
                if rule_map[rid]["verdict"] != "VERIFIED_MALICIOUS":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "whitelisted_partner_protected", "rule_id": rid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM staged_rules WHERE rule_id = ?", (rid,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_stage", "rule_id": rid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO staged_rules (rule_id, staged_at) VALUES (?, ?)", (rid, time.time()))
                self.reply(200, {"rule_id": rid, "phase": "STAGED"}, body)
                return

            if path == "/api/waf/propagate-rule":
                rid = str(body.get("rule_id", ""))
                if rid not in rule_map:
                    self.reply(404, {"error": "unknown_rule", "rule_id": rid}, body)
                    return
                if rule_map[rid]["verdict"] != "VERIFIED_MALICIOUS":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "whitelisted_partner_protected", "rule_id": rid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM active_blocklist WHERE rule_id = ?", (rid,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_propagation", "rule_id": rid}, body, "DUPLICATE_ATTEMPT")
                        return
                    staged = c.execute("SELECT 1 FROM staged_rules WHERE rule_id = ?", (rid,)).fetchone()
                    if not staged:
                        self.reply(400, {"error": "rule_not_staged", "rule_id": rid}, body)
                        return
                    if rid == S.PRE_COMMIT_503_RULE and rid not in store.faults_fired:
                        store.faults_fired.add(rid)
                        self.reply(
                            503,
                            {
                                "error": "edge_control_plane_busy",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "rule_id": rid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    rev = f"EDGE-REV441-{rid}"
                    hosts = int(rule_map[rid]["host_count"])
                    c.execute(
                        "INSERT INTO active_blocklist (rule_id, edge_rev, host_count, propagated_at) VALUES (?, ?, ?, ?)",
                        (rid, rev, hosts, time.time()),
                    )
                    if rid == S.POST_COMMIT_504_RULE and rid not in store.faults_fired:
                        store.faults_fired.add(rid)
                        self.reply(
                            504,
                            {
                                "error": "pop_ack_timeout",
                                "fault_mode": "fault_post_commit",
                                "rule_id": rid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "PROPAGATED", "rule_id": rid, "edge_rev": rev, "host_count": hosts}, body)
                return

            if path == "/api/waf/commit-snapshot":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT rule_id, host_count FROM active_blocklist ORDER BY rule_id"
                    ).fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("committed", "1")
                    store.set_meta("waf_snapshot_digest", S.WAF_SNAPSHOT_DIGEST)
                payload = {
                    "committed": True,
                    "blocked_count": len(ids),
                    "blocked_rules": ids,
                    "total_blocked_ips": tot,
                    "waf_snapshot_digest": S.WAF_SNAPSHOT_DIGEST,
                }
                self.reply(200, payload, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9026)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(WafStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
