#!/usr/bin/env python3
"""HTTP+SQLite 2PC service for m06-med-16-kindness-7 (Clinical Trial Randomization Drug-Kit Shipment)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import rand_seed as S


class RandStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "rand_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS trial_sites (
                    site_id TEXT PRIMARY KEY,
                    hospital TEXT NOT NULL,
                    irb_status TEXT NOT NULL,
                    kits_requested INTEGER NOT NULL,
                    arm_allocation TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kit_reservations (
                    site_id TEXT PRIMARY KEY,
                    reserved_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS kit_shipments (
                    site_id TEXT PRIMARY KEY,
                    waybill_id TEXT NOT NULL,
                    kits_shipped INTEGER NOT NULL,
                    shipped_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wave_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for s in S.SITES:
                c.execute(
                    "INSERT OR IGNORE INTO trial_sites (site_id, hospital, irb_status, kits_requested, arm_allocation) VALUES (?, ?, ?, ?, ?)",
                    (s["site_id"], s["hospital"], s["irb_status"], s["kits_requested"], s["arm_allocation"]),
                )
            for k, v in [
                ("protocol_id", S.PROTOCOL_ID),
                ("finalized", "0"),
                ("gcp_wave_seal", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO wave_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO wave_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: RandStore):
    site_map = {s["site_id"]: s for s in S.SITES}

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
            if path == "/api/rand/sites":
                self.reply(200, {"protocol_id": S.PROTOCOL_ID, "wave_id": S.WAVE_ID, "sites": S.SITES})
                return
            if path == "/api/rand/depot-stock":
                self.reply(
                    200,
                    {
                        "protocol_id": S.PROTOCOL_ID,
                        "lot_pool": S.DEPOT_LOT_POOL,
                        "available_kits": S.DEPOT_AVAILABLE_KITS,
                    },
                )
                return
            if path == "/api/rand/cold-chain-policy":
                self.reply(
                    200,
                    {
                        "protocol_id": S.PROTOCOL_ID,
                        "temp_band_c": [2.0, 8.0],
                        "logger_required": True,
                        "max_excursion_min": 30,
                    },
                )
                return
            if path == "/api/rand/shipment-ledger":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT site_id, waybill_id, kits_shipped FROM kit_shipments ORDER BY site_id"
                    ).fetchall()
                items = [{"site_id": r[0], "waybill_id": r[1], "kits_shipped": r[2]} for r in rows]
                self.reply(200, {"shipments": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/rand/reserve":
                sid = str(body.get("site_id", ""))
                if sid not in site_map:
                    self.reply(404, {"error": "unknown_site", "site_id": sid}, body)
                    return
                if site_map[sid]["irb_status"] != "ACTIVE":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "irb_suspended_site", "site_id": sid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM kit_reservations WHERE site_id = ?", (sid,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_reservation", "site_id": sid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO kit_reservations (site_id, reserved_at) VALUES (?, ?)", (sid, time.time()))
                self.reply(200, {"site_id": sid, "phase": "RESERVED"}, body)
                return

            if path == "/api/rand/ship":
                sid = str(body.get("site_id", ""))
                if sid not in site_map:
                    self.reply(404, {"error": "unknown_site", "site_id": sid}, body)
                    return
                if site_map[sid]["irb_status"] != "ACTIVE":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "irb_suspended_site", "site_id": sid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM kit_shipments WHERE site_id = ?", (sid,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_shipment", "site_id": sid}, body, "DUPLICATE_ATTEMPT")
                        return
                    res = c.execute("SELECT 1 FROM kit_reservations WHERE site_id = ?", (sid,)).fetchone()
                    if not res:
                        self.reply(400, {"error": "site_not_reserved", "site_id": sid}, body)
                        return
                    if sid == S.PRE_COMMIT_503_SITE and sid not in store.faults_fired:
                        store.faults_fired.add(sid)
                        self.reply(
                            503,
                            {
                                "error": "depot_carrier_unavailable",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "site_id": sid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    waybill = f"AWB-ONC304-{sid}"
                    kits = int(site_map[sid]["kits_requested"])
                    c.execute(
                        "INSERT INTO kit_shipments (site_id, waybill_id, kits_shipped, shipped_at) VALUES (?, ?, ?, ?)",
                        (sid, waybill, kits, time.time()),
                    )
                    if sid == S.POST_COMMIT_504_SITE and sid not in store.faults_fired:
                        store.faults_fired.add(sid)
                        self.reply(
                            504,
                            {
                                "error": "iwrs_ack_timeout",
                                "fault_mode": "fault_post_commit",
                                "site_id": sid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "SHIPPED", "site_id": sid, "waybill_id": waybill, "kits_shipped": kits}, body)
                return

            if path == "/api/rand/finalize-wave":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT site_id, kits_shipped FROM kit_shipments ORDER BY site_id"
                    ).fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("finalized", "1")
                    store.set_meta("gcp_wave_seal", S.GCP_WAVE_SEAL)
                payload = {
                    "finalized": True,
                    "shipped_count": len(ids),
                    "shipped_sites": ids,
                    "total_kits_shipped": tot,
                    "gcp_wave_seal": S.GCP_WAVE_SEAL,
                }
                self.reply(200, payload, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9024)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(RandStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
