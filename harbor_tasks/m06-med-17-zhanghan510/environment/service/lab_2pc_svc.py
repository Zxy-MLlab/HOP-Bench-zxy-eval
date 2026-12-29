#!/usr/bin/env python3
"""Root HTTP+SQLite daemon for m06-med-17-zhanghan510 (Hospital Lab Reference-Sample Cold-Courier 2PC Dispatch)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import lab_seed as S


class LabStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "lab_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS specimen_batches (
                    batch_id TEXT PRIMARY KEY,
                    assay_panel TEXT NOT NULL,
                    qc_status TEXT NOT NULL,
                    vial_count INTEGER NOT NULL,
                    target_temp_c INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS packed_batches (
                    batch_id TEXT PRIMARY KEY,
                    packed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dispatched_batches (
                    batch_id TEXT PRIMARY KEY,
                    tracking_code TEXT NOT NULL,
                    vial_count INTEGER NOT NULL,
                    dispatched_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for b in S.BATCHES:
                c.execute(
                    "INSERT OR IGNORE INTO specimen_batches (batch_id, assay_panel, qc_status, vial_count, target_temp_c) VALUES (?, ?, ?, ?, ?)",
                    (b["batch_id"], b["assay_panel"], b["qc_status"], b["vial_count"], b["target_temp_c"]),
                )
            for k, v in [
                ("run_id", S.RUN_ID),
                ("locked", "0"),
                ("clia_manifest_seal", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO run_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO run_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: LabStore):
    batch_map = {b["batch_id"]: b for b in S.BATCHES}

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
            if path == "/api/lab/batches":
                self.reply(200, {"run_id": S.RUN_ID, "batches": S.BATCHES})
                return
            if path == "/api/lab/courier-capacity":
                self.reply(
                    200,
                    {
                        "run_id": S.RUN_ID,
                        "courier_route": S.COURIER_ROUTE,
                        "max_vials_capacity": S.MAX_VIALS_CAPACITY,
                        "dry_ice_kg_available": 45,
                    },
                )
                return
            if path == "/api/lab/temp-limits":
                self.reply(
                    200,
                    {
                        "run_id": S.RUN_ID,
                        "bands_c": {"refrigerated": [2, 8], "frozen": [-25, -15], "ultra_low": [-85, -70]},
                    },
                )
                return
            if path == "/api/lab/manifest":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT batch_id, tracking_code, vial_count FROM dispatched_batches ORDER BY batch_id"
                    ).fetchall()
                items = [{"batch_id": r[0], "tracking_code": r[1], "vial_count": r[2]} for r in rows]
                self.reply(200, {"dispatched": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/lab/pack":
                bid = str(body.get("batch_id", ""))
                if bid not in batch_map:
                    self.reply(404, {"error": "unknown_batch", "batch_id": bid}, body)
                    return
                if batch_map[bid]["qc_status"] != "VALID":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "qc_rejected_batch", "batch_id": bid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM packed_batches WHERE batch_id = ?", (bid,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_pack", "batch_id": bid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO packed_batches (batch_id, packed_at) VALUES (?, ?)", (bid, time.time()))
                self.reply(200, {"batch_id": bid, "phase": "PACKED"}, body)
                return

            if path == "/api/lab/dispatch":
                bid = str(body.get("batch_id", ""))
                if bid not in batch_map:
                    self.reply(404, {"error": "unknown_batch", "batch_id": bid}, body)
                    return
                if batch_map[bid]["qc_status"] != "VALID":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "qc_rejected_batch", "batch_id": bid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM dispatched_batches WHERE batch_id = ?", (bid,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_dispatch", "batch_id": bid}, body, "DUPLICATE_ATTEMPT")
                        return
                    packed = c.execute("SELECT 1 FROM packed_batches WHERE batch_id = ?", (bid,)).fetchone()
                    if not packed:
                        self.reply(400, {"error": "batch_not_packed", "batch_id": bid}, body)
                        return
                    if bid == S.PRE_COMMIT_503_BATCH and bid not in store.faults_fired:
                        store.faults_fired.add(bid)
                        self.reply(
                            503,
                            {
                                "error": "courier_scanner_offline",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "batch_id": bid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    track = f"CRYO-W19-{bid}"
                    vials = int(batch_map[bid]["vial_count"])
                    c.execute(
                        "INSERT INTO dispatched_batches (batch_id, tracking_code, vial_count, dispatched_at) VALUES (?, ?, ?, ?)",
                        (bid, track, vials, time.time()),
                    )
                    if bid == S.POST_COMMIT_504_BATCH and bid not in store.faults_fired:
                        store.faults_fired.add(bid)
                        self.reply(
                            504,
                            {
                                "error": "courier_gateway_timeout",
                                "fault_mode": "fault_post_commit",
                                "batch_id": bid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "DISPATCHED", "batch_id": bid, "tracking_code": track, "vial_count": vials}, body)
                return

            if path == "/api/lab/lock-manifest":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT batch_id, vial_count FROM dispatched_batches ORDER BY batch_id"
                    ).fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("locked", "1")
                    store.set_meta("clia_manifest_seal", S.CLIA_MANIFEST_SEAL)
                payload = {
                    "locked": True,
                    "dispatched_count": len(ids),
                    "dispatched_batches": ids,
                    "total_vials_dispatched": tot,
                    "clia_manifest_seal": S.CLIA_MANIFEST_SEAL,
                }
                self.reply(200, payload, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9025)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(LabStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
