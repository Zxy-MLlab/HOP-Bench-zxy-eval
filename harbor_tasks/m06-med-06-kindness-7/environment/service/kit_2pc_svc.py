#!/usr/bin/env python3
"""Root-isolated Surgical Implant Sterile-Kit 2PC Release daemon (m06-med-06-kindness-7)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import kit_seed as S


class KitStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "kit_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS implant_kits (
                    kit_id TEXT PRIMARY KEY,
                    implant_name TEXT NOT NULL,
                    or_suite TEXT NOT NULL,
                    units INTEGER NOT NULL,
                    sterility_state TEXT NOT NULL,
                    seal_note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS reserved_trays (
                    kit_id TEXT PRIMARY KEY,
                    reserved_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS released_kits (
                    kit_id TEXT PRIMARY KEY,
                    udi_release_tag TEXT NOT NULL,
                    units INTEGER NOT NULL,
                    released_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cssd_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for k in S.KITS:
                c.execute(
                    "INSERT OR IGNORE INTO implant_kits (kit_id, implant_name, or_suite, units, sterility_state, seal_note) VALUES (?, ?, ?, ?, ?, ?)",
                    (k["kit_id"], k["implant_name"], k["or_suite"], k["units"], k["sterility_state"], k["seal_note"]),
                )
            for k, v in [
                ("release_window", S.RELEASE_WINDOW),
                ("sealed", "0"),
                ("cssd_seal", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO cssd_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO cssd_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: KitStore):
    kit_map = {k["kit_id"]: k for k in S.KITS}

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
            if path == "/api/kits/inventory":
                self.reply(200, {"release_window": S.RELEASE_WINDOW, "kits": S.KITS})
                return
            if path == "/api/kits/autoclave":
                self.reply(
                    200,
                    {
                        "release_window": S.RELEASE_WINDOW,
                        "autoclave_batch": S.AUTOCLAVE_BATCH,
                        "bio_indicator_pass": True,
                    },
                )
                return
            if path == "/api/kits/released":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT kit_id, udi_release_tag, units FROM released_kits ORDER BY kit_id"
                    ).fetchall()
                items = [{"kit_id": r[0], "udi_release_tag": r[1], "units": r[2]} for r in rows]
                self.reply(200, {"released": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/kits/reserve":
                kid = str(body.get("kit_id", ""))
                if kid not in kit_map:
                    self.reply(404, {"error": "unknown_kit", "kit_id": kid}, body)
                    return
                if kit_map[kid]["sterility_state"] != "STERILE_PASS":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "expired_sterile_seal", "kit_id": kid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    if c.execute("SELECT 1 FROM reserved_trays WHERE kit_id = ?", (kid,)).fetchone():
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_tray_reserve", "kit_id": kid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO reserved_trays (kit_id, reserved_at) VALUES (?, ?)", (kid, time.time()))
                self.reply(200, {"kit_id": kid, "phase": "TRAY_RESERVED"}, body)
                return

            if path == "/api/kits/release":
                kid = str(body.get("kit_id", ""))
                if kid not in kit_map:
                    self.reply(404, {"error": "unknown_kit", "kit_id": kid}, body)
                    return
                if kit_map[kid]["sterility_state"] != "STERILE_PASS":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "expired_sterile_seal", "kit_id": kid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    if c.execute("SELECT 1 FROM released_kits WHERE kit_id = ?", (kid,)).fetchone():
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_kit_release", "kit_id": kid}, body, "DUPLICATE_ATTEMPT")
                        return
                    if not c.execute("SELECT 1 FROM reserved_trays WHERE kit_id = ?", (kid,)).fetchone():
                        self.reply(400, {"error": "tray_not_reserved", "kit_id": kid}, body)
                        return
                    if kid == S.PRE_COMMIT_503_KIT and kid not in store.faults_fired:
                        store.faults_fired.add(kid)
                        self.reply(
                            503,
                            {
                                "error": "rfid_cabinet_lock_busy",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "kit_id": kid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    tag = f"UDI-REL-{kid}"
                    units = int(kit_map[kid]["units"])
                    c.execute(
                        "INSERT INTO released_kits (kit_id, udi_release_tag, units, released_at) VALUES (?, ?, ?, ?)",
                        (kid, tag, units, time.time()),
                    )
                    if kid == S.POST_COMMIT_504_KIT and kid not in store.faults_fired:
                        store.faults_fired.add(kid)
                        self.reply(
                            504,
                            {
                                "error": "or_handoff_ack_timeout",
                                "fault_mode": "fault_post_commit",
                                "kit_id": kid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "RELEASED", "kit_id": kid, "udi_release_tag": tag, "units": units}, body)
                return

            if path == "/api/kits/seal":
                with store.lock, store._conn() as c:
                    rows = c.execute("SELECT kit_id, units FROM released_kits ORDER BY kit_id").fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("sealed", "1")
                    store.set_meta("cssd_seal", S.CSSD_SEAL)
                payload = {
                    "sealed": True,
                    "released_count": len(ids),
                    "released_kits": ids,
                    "total_released_units": tot,
                    "cssd_seal": S.CSSD_SEAL,
                }
                self.reply(200, payload, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9023)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(KitStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
