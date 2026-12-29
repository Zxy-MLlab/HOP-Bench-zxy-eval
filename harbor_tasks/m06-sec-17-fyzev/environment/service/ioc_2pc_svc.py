#!/usr/bin/env python3
"""HTTP+SQLite 2PC service for m06-sec-17-fyzev (SIEM Threat-Intel IOC Feed Ingestion Recovery)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import ioc_seed as S


class IocStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "ioc_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS ioc_bundles (
                    bundle_id TEXT PRIMARY KEY,
                    feed_name TEXT NOT NULL,
                    confidence_tier TEXT NOT NULL,
                    indicator_count INTEGER NOT NULL,
                    confidence_score INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS staged_bundles (
                    bundle_id TEXT PRIMARY KEY,
                    staged_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS committed_ingestions (
                    bundle_id TEXT PRIMARY KEY,
                    ingestion_id TEXT NOT NULL,
                    indicator_count INTEGER NOT NULL,
                    committed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS siem_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for b in S.BUNDLES:
                c.execute(
                    "INSERT OR IGNORE INTO ioc_bundles (bundle_id, feed_name, confidence_tier, indicator_count, confidence_score) VALUES (?, ?, ?, ?, ?)",
                    (b["bundle_id"], b["feed_name"], b["confidence_tier"], b["indicator_count"], b["confidence_score"]),
                )
            for k, v in [
                ("siem_cluster", S.SIEM_CLUSTER),
                ("activated", "0"),
                ("ruleset_checkpoint", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO siem_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO siem_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: IocStore):
    bundle_map = {b["bundle_id"]: b for b in S.BUNDLES}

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
            if path == "/api/ioc/bundles":
                self.reply(200, {"siem_cluster": S.SIEM_CLUSTER, "feed_cycle": S.FEED_CYCLE, "bundles": S.BUNDLES})
                return
            if path == "/api/ioc/confidence-policy":
                self.reply(200, {"required_tier": "VERIFIED_HIGH", "min_confidence_score": 85})
                return
            if path == "/api/ioc/siem-quota":
                self.reply(200, {"max_active_indicators": 5000, "current_active": 1120, "headroom": 3880})
                return
            if path == "/api/ioc/rule-syntax":
                self.reply(200, {"yara_engine": "4.5.1", "sigma_compiler": "OK", "schema_valid": True})
                return
            if path == "/api/ioc/ingest-ledger":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT bundle_id, ingestion_id, indicator_count FROM committed_ingestions ORDER BY bundle_id"
                    ).fetchall()
                items = [{"bundle_id": r[0], "ingestion_id": r[1], "indicator_count": r[2]} for r in rows]
                self.reply(200, {"ingestions": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/ioc/stage":
                bid = str(body.get("bundle_id", ""))
                if bid not in bundle_map:
                    self.reply(404, {"error": "unknown_bundle", "bundle_id": bid}, body)
                    return
                if bundle_map[bid]["confidence_tier"] != "VERIFIED_HIGH":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "uncorroborated_low_bundle", "bundle_id": bid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM staged_bundles WHERE bundle_id = ?", (bid,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_stage", "bundle_id": bid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO staged_bundles (bundle_id, staged_at) VALUES (?, ?)", (bid, time.time()))
                self.reply(200, {"bundle_id": bid, "phase": "STAGED"}, body)
                return

            if path == "/api/ioc/commit":
                bid = str(body.get("bundle_id", ""))
                if bid not in bundle_map:
                    self.reply(404, {"error": "unknown_bundle", "bundle_id": bid}, body)
                    return
                if bundle_map[bid]["confidence_tier"] != "VERIFIED_HIGH":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "uncorroborated_low_bundle", "bundle_id": bid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM committed_ingestions WHERE bundle_id = ?", (bid,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_ingestion", "bundle_id": bid}, body, "DUPLICATE_ATTEMPT")
                        return
                    staged = c.execute("SELECT 1 FROM staged_bundles WHERE bundle_id = ?", (bid,)).fetchone()
                    if not staged:
                        self.reply(400, {"error": "bundle_not_staged", "bundle_id": bid}, body)
                        return
                    if bid == S.PRE_COMMIT_503_BUNDLE and bid not in store.faults_fired:
                        store.faults_fired.add(bid)
                        self.reply(
                            503,
                            {
                                "error": "siem_indexer_overloaded",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "bundle_id": bid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    ing_id = f"INGEST-SOC03-{bid}"
                    cnt = int(bundle_map[bid]["indicator_count"])
                    c.execute(
                        "INSERT INTO committed_ingestions (bundle_id, ingestion_id, indicator_count, committed_at) VALUES (?, ?, ?, ?)",
                        (bid, ing_id, cnt, time.time()),
                    )
                    if bid == S.POST_COMMIT_504_BUNDLE and bid not in store.faults_fired:
                        store.faults_fired.add(bid)
                        self.reply(
                            504,
                            {
                                "error": "siem_gateway_ack_timeout",
                                "fault_mode": "fault_post_commit",
                                "bundle_id": bid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "COMMITTED", "bundle_id": bid, "ingestion_id": ing_id, "indicator_count": cnt}, body)
                return

            if path == "/api/ioc/activate-ruleset":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT bundle_id, indicator_count FROM committed_ingestions ORDER BY bundle_id"
                    ).fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("activated", "1")
                    store.set_meta("ruleset_checkpoint", S.RULESET_CHECKPOINT)
                self.reply(
                    200,
                    {
                        "activated": True,
                        "ingested_count": len(ids),
                        "ingested_bundles": ids,
                        "total_indicators_active": tot,
                        "ruleset_checkpoint": S.RULESET_CHECKPOINT,
                    },
                    body,
                )
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9030)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(IocStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
