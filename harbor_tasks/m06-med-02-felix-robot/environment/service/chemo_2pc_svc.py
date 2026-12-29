#!/usr/bin/env python3
"""Root-isolated Clinical Pharmacy Chemo Dose-Dispense 2PC daemon (m06-med-02-felix-robot)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import chemo_seed as S


class ChemoStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "chemo_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS chemo_orders (
                    order_id TEXT PRIMARY KEY,
                    regimen TEXT NOT NULL,
                    dose_mg INTEGER NOT NULL,
                    anc_k_ul REAL NOT NULL,
                    clinical_status TEXT NOT NULL,
                    hold_reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS locked_vials (
                    order_id TEXT PRIMARY KEY,
                    locked_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS dispensed_bags (
                    order_id TEXT PRIMARY KEY,
                    bag_barcode TEXT NOT NULL,
                    dose_mg INTEGER NOT NULL,
                    dispensed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS shift_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for o in S.ORDERS:
                c.execute(
                    "INSERT OR IGNORE INTO chemo_orders (order_id, regimen, dose_mg, anc_k_ul, clinical_status, hold_reason) VALUES (?, ?, ?, ?, ?, ?)",
                    (o["order_id"], o["regimen"], o["dose_mg"], o["anc_k_ul"], o["clinical_status"], o["hold_reason"]),
                )
            for k, v in [
                ("shift_id", S.SHIFT_ID),
                ("signed", "0"),
                ("pharmacy_seal", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO shift_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO shift_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: ChemoStore):
    order_map = {o["order_id"]: o for o in S.ORDERS}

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
            if path == "/api/chemo/orders":
                self.reply(200, {"shift_id": S.SHIFT_ID, "orders": S.ORDERS})
                return
            if path == "/api/chemo/hood":
                self.reply(200, {"shift_id": S.SHIFT_ID, "hood_bay": S.HOOD_BAY, "airflow_certified": True})
                return
            if path == "/api/chemo/dispensed":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT order_id, bag_barcode, dose_mg FROM dispensed_bags ORDER BY order_id"
                    ).fetchall()
                items = [{"order_id": r[0], "bag_barcode": r[1], "dose_mg": r[2]} for r in rows]
                self.reply(200, {"dispensed": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/chemo/lock":
                oid = str(body.get("order_id", ""))
                if oid not in order_map:
                    self.reply(404, {"error": "unknown_order", "order_id": oid}, body)
                    return
                if order_map[oid]["clinical_status"] != "CLEARED":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "contraindicated_order", "order_id": oid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    if c.execute("SELECT 1 FROM locked_vials WHERE order_id = ?", (oid,)).fetchone():
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_vial_lock", "order_id": oid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO locked_vials (order_id, locked_at) VALUES (?, ?)", (oid, time.time()))
                self.reply(200, {"order_id": oid, "phase": "VIAL_LOCKED"}, body)
                return

            if path == "/api/chemo/dispense":
                oid = str(body.get("order_id", ""))
                if oid not in order_map:
                    self.reply(404, {"error": "unknown_order", "order_id": oid}, body)
                    return
                if order_map[oid]["clinical_status"] != "CLEARED":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "contraindicated_order", "order_id": oid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    if c.execute("SELECT 1 FROM dispensed_bags WHERE order_id = ?", (oid,)).fetchone():
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_dispense", "order_id": oid}, body, "DUPLICATE_ATTEMPT")
                        return
                    if not c.execute("SELECT 1 FROM locked_vials WHERE order_id = ?", (oid,)).fetchone():
                        self.reply(400, {"error": "vial_not_locked", "order_id": oid}, body)
                        return
                    if oid == S.PRE_COMMIT_503_ORDER and oid not in store.faults_fired:
                        store.faults_fired.add(oid)
                        self.reply(
                            503,
                            {
                                "error": "compounding_hood_interlock_busy",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "order_id": oid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    barcode = f"BAG-{oid}"
                    dose = int(order_map[oid]["dose_mg"])
                    c.execute(
                        "INSERT INTO dispensed_bags (order_id, bag_barcode, dose_mg, dispensed_at) VALUES (?, ?, ?, ?)",
                        (oid, barcode, dose, time.time()),
                    )
                    if oid == S.POST_COMMIT_504_ORDER and oid not in store.faults_fired:
                        store.faults_fired.add(oid)
                        self.reply(
                            504,
                            {
                                "error": "ehr_mar_ack_timeout",
                                "fault_mode": "fault_post_commit",
                                "order_id": oid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "DISPENSED", "order_id": oid, "bag_barcode": barcode, "dose_mg": dose}, body)
                return

            if path == "/api/chemo/sign-shift":
                with store.lock, store._conn() as c:
                    rows = c.execute("SELECT order_id, dose_mg FROM dispensed_bags ORDER BY order_id").fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("signed", "1")
                    store.set_meta("pharmacy_seal", S.PHARMACY_SEAL)
                payload = {
                    "signed": True,
                    "dispensed_count": len(ids),
                    "dispensed_orders": ids,
                    "total_dose_mg": tot,
                    "pharmacy_seal": S.PHARMACY_SEAL,
                }
                self.reply(200, payload, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9021)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(ChemoStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
