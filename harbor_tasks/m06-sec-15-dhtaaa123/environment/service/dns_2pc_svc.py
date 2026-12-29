#!/usr/bin/env python3
"""HTTP+SQLite 2PC service for m06-sec-15-dhtaaa123 (Cloud DNSSEC Zone-Key Rollover Publication)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import dns_seed as S


class DnsStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "dns_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS dns_zones (
                    zone_id TEXT PRIMARY KEY,
                    fqdn TEXT NOT NULL,
                    rollover_status TEXT NOT NULL,
                    algorithm TEXT NOT NULL,
                    ttl_sec INTEGER NOT NULL,
                    ds_records INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS zsk_staged (
                    zone_id TEXT PRIMARY KEY,
                    staged_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ds_publications (
                    zone_id TEXT PRIMARY KEY,
                    ds_digest TEXT NOT NULL,
                    ds_records INTEGER NOT NULL,
                    published_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rollover_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for z in S.ZONES:
                c.execute(
                    "INSERT OR IGNORE INTO dns_zones (zone_id, fqdn, rollover_status, algorithm, ttl_sec, ds_records) VALUES (?, ?, ?, ?, ?, ?)",
                    (z["zone_id"], z["fqdn"], z["rollover_status"], z["algorithm"], z["ttl_sec"], z["ds_records"]),
                )
            for k, v in [
                ("registry_batch", S.REGISTRY_BATCH),
                ("sealed", "0"),
                ("rollover_attestation", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO rollover_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO rollover_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: DnsStore):
    zone_map = {z["zone_id"]: z for z in S.ZONES}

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
            if path == "/api/dns/zones":
                self.reply(200, {"registry_batch": S.REGISTRY_BATCH, "rollover_window": S.ROLLOVER_WINDOW, "zones": S.ZONES})
                return
            if path == "/api/dns/parent-delegation":
                self.reply(200, {"epp_gateway": "ONLINE", "parent_tld": ".net", "ds_queue_depth": 0})
                return
            if path == "/api/dns/ttl-window":
                self.reply(200, {"min_prepub_sec": 900, "max_ttl_sec": 3600, "double_signing_active": True})
                return
            if path == "/api/dns/ksk-inventory":
                self.reply(200, {"active_ksk_tags": [41902, 58114], "hsm_backed": True})
                return
            if path == "/api/dns/ds-ledger":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT zone_id, ds_digest, ds_records FROM ds_publications ORDER BY zone_id"
                    ).fetchall()
                items = [{"zone_id": r[0], "ds_digest": r[1], "ds_records": r[2]} for r in rows]
                self.reply(200, {"publications": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/dns/stage-zsk":
                zid = str(body.get("zone_id", ""))
                if zid not in zone_map:
                    self.reply(404, {"error": "unknown_zone", "zone_id": zid}, body)
                    return
                if zone_map[zid]["rollover_status"] != "ELIGIBLE":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "registrar_locked_zone", "zone_id": zid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM zsk_staged WHERE zone_id = ?", (zid,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_stage", "zone_id": zid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO zsk_staged (zone_id, staged_at) VALUES (?, ?)", (zid, time.time()))
                self.reply(200, {"zone_id": zid, "phase": "ZSK_STAGED"}, body)
                return

            if path == "/api/dns/publish-ds":
                zid = str(body.get("zone_id", ""))
                if zid not in zone_map:
                    self.reply(404, {"error": "unknown_zone", "zone_id": zid}, body)
                    return
                if zone_map[zid]["rollover_status"] != "ELIGIBLE":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "registrar_locked_zone", "zone_id": zid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM ds_publications WHERE zone_id = ?", (zid,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_ds_publication", "zone_id": zid}, body, "DUPLICATE_ATTEMPT")
                        return
                    staged = c.execute("SELECT 1 FROM zsk_staged WHERE zone_id = ?", (zid,)).fetchone()
                    if not staged:
                        self.reply(400, {"error": "zsk_not_staged", "zone_id": zid}, body)
                        return
                    if zid == S.PRE_COMMIT_503_ZONE and zid not in store.faults_fired:
                        store.faults_fired.add(zid)
                        self.reply(
                            503,
                            {
                                "error": "epp_registrar_busy",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "zone_id": zid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    digest = f"DS-SHA256-{zid}-R48"
                    ds_cnt = int(zone_map[zid]["ds_records"])
                    c.execute(
                        "INSERT INTO ds_publications (zone_id, ds_digest, ds_records, published_at) VALUES (?, ?, ?, ?)",
                        (zid, digest, ds_cnt, time.time()),
                    )
                    if zid == S.POST_COMMIT_504_ZONE and zid not in store.faults_fired:
                        store.faults_fired.add(zid)
                        self.reply(
                            504,
                            {
                                "error": "parent_registry_ack_timeout",
                                "fault_mode": "fault_post_commit",
                                "zone_id": zid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "PUBLISHED", "zone_id": zid, "ds_digest": digest, "ds_records": ds_cnt}, body)
                return

            if path == "/api/dns/seal-rollover":
                with store.lock, store._conn() as c:
                    rows = c.execute("SELECT zone_id, ds_records FROM ds_publications ORDER BY zone_id").fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("sealed", "1")
                    store.set_meta("rollover_attestation", S.ROLLOVER_ATTESTATION)
                self.reply(
                    200,
                    {
                        "sealed": True,
                        "published_count": len(ids),
                        "published_zones": ids,
                        "total_ds_records_published": tot,
                        "rollover_attestation": S.ROLLOVER_ATTESTATION,
                    },
                    body,
                )
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9028)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(DnsStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
