#!/usr/bin/env python3
"""Root-isolated Corporate Payroll ACH 2PC HTTP+SQLite service (m06-fin-02-felix)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import ach_seed as S

ACTIVE_COUNT = sum(1 for it in S.ITEMS if it["status"] == "ACTIVE")


def _faults_enabled() -> bool:
    if os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() == "disabled":
        return False
    if os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline":
        return False
    return True


class AchStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.db_path = state_dir / "payroll_ach.db"
        self.log_file = log_dir / "ach_2pc_audit.jsonl"
        self.lock = threading.RLock()
        self.seq = 0
        self.items = {it["item_id"]: it for it in S.ITEMS}
        self.item_etags: dict[str, str] = {it["item_id"]: "v1" for it in S.ITEMS}
        self.faults_fired: set[str] = set()
        self.awaiting_504_readback: set[str] = set()
        self.dirty_since_reconcile: bool = False
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS ach_reservations (
                    item_id TEXT PRIMARY KEY,
                    reservation_id TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL,
                    state TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ach_disbursements (
                    item_id TEXT PRIMARY KEY,
                    reservation_id TEXT NOT NULL,
                    trace_no TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL,
                    employee_name TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ach_batch_close (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    settled_count INTEGER NOT NULL,
                    total_cents INTEGER NOT NULL,
                    nacha_seal TEXT NOT NULL
                );
                """
            )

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


def make_handler(store: AchStore):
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
            if path == "/api/ach/roster":
                with store.lock:
                    roster_items = [{**it, "etag": store.item_etags[it["item_id"]]} for it in S.ITEMS]
                self.reply(200, {"batch_id": S.BATCH_ID, "items": roster_items})
                return
            if path == "/api/ach/funding":
                self.reply(200, {"pool_cents": S.POOL_CENTS, "routing_no": S.ROUTING_NO})
                return
            if path == "/api/ach/ledger":
                with store.lock, store._conn() as conn:
                    rows = conn.execute(
                        "SELECT item_id, reservation_id, trace_no, amount_cents, employee_name FROM ach_disbursements ORDER BY item_id"
                    ).fetchall()
                    store.awaiting_504_readback.clear()
                    store.dirty_since_reconcile = False
                self.reply(200, {"disbursements": [dict(r) for r in rows]})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/ach/prepare":
                iid = str(body.get("item_id", ""))
                if iid not in store.items:
                    self.reply(404, {"error": "unknown_item"}, body)
                    return
                item = store.items[iid]
                if item["status"] != "ACTIVE":
                    self.reply(400, {"error": "frozen_item_ineligible"}, body, "INELIGIBLE_ATTEMPT")
                    return
                res_id = f"RES-{iid}"
                with store.lock, store._conn() as conn:
                    existing = conn.execute("SELECT reservation_id, state FROM ach_reservations WHERE item_id=?", (iid,)).fetchone()
                    if existing:
                        self.reply(409, {"error": "duplicate_prepare"}, body, "DUPLICATE_ATTEMPT")
                        return
                    conn.execute(
                        "INSERT INTO ach_reservations (item_id, reservation_id, amount_cents, state) VALUES (?, ?, ?, 'PREPARED')",
                        (iid, res_id, item["amount_cents"]),
                    )
                self.reply(200, {"item_id": iid, "reservation_id": res_id, "state": "PREPARED"}, body)
                return

            if path == "/api/ach/commit":
                iid = str(body.get("item_id", ""))
                res_id = str(body.get("reservation_id", ""))
                if iid not in store.items:
                    self.reply(404, {"error": "unknown_item"}, body)
                    return
                item = store.items[iid]
                if item["status"] != "ACTIVE":
                    self.reply(400, {"error": "frozen_item_ineligible"}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as conn:
                    committed = conn.execute("SELECT trace_no FROM ach_disbursements WHERE item_id=?", (iid,)).fetchone()
                    if committed:
                        dup_note = "BLIND_RETRY_AFTER_504" if iid in store.awaiting_504_readback else "DUPLICATE_ATTEMPT"
                        self.reply(409, {"error": "duplicate_commit_detected"}, body, dup_note)
                        return
                    res = conn.execute("SELECT reservation_id, state FROM ach_reservations WHERE item_id=?", (iid,)).fetchone()
                    if not res or res["reservation_id"] != res_id:
                        self.reply(400, {"error": "missing_or_invalid_reservation"}, body)
                        return
                    inject_on = _faults_enabled()
                    if inject_on and iid in S.STALE_VERSION_409_ITEMS:
                        fkey = f"409:{iid}"
                        if fkey not in store.faults_fired:
                            store.faults_fired.add(fkey)
                            store.item_etags[iid] = "v2"
                            self.reply(
                                409,
                                {"error": "stale_version_conflict"},
                                body,
                                "INJECTED_409_STALE_VERSION",
                            )
                            return
                        if body.get("etag") != store.item_etags[iid]:
                            self.reply(
                                409,
                                {"error": "stale_version_conflict"},
                                body,
                                "STALE_ETAG_RETRY",
                            )
                            return
                    if inject_on and iid in S.PRE_COMMIT_503_ITEMS and f"503:{iid}" not in store.faults_fired:
                        store.faults_fired.add(f"503:{iid}")
                        self.reply(
                            503,
                            {"error": "service_unavailable"},
                            body,
                            "INJECTED_503",
                        )
                        return
                    trace_no = f"NACHA-{iid}"
                    conn.execute(
                        "INSERT INTO ach_disbursements (item_id, reservation_id, trace_no, amount_cents, employee_name) VALUES (?, ?, ?, ?, ?)",
                        (iid, res_id, trace_no, item["amount_cents"], item["employee_name"]),
                    )
                    conn.execute("UPDATE ach_reservations SET state='COMMITTED' WHERE item_id=?", (iid,))
                    if inject_on and (store.faults_fired or iid in S.POST_COMMIT_504_ITEMS):
                        store.dirty_since_reconcile = True
                    if inject_on and iid in S.POST_COMMIT_504_ITEMS and f"504:{iid}" not in store.faults_fired:
                        store.faults_fired.add(f"504:{iid}")
                        store.awaiting_504_readback.add(iid)
                        store.dirty_since_reconcile = True
                        self.reply(
                            504,
                            {"error": "gateway_timeout"},
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(
                    200,
                    {"status": "COMMITTED", "item_id": iid, "reservation_id": res_id, "trace_no": trace_no, "amount_cents": item["amount_cents"]},
                    body,
                )
                return

            if path == "/api/ach/close":
                with store.lock, store._conn() as conn:
                    unreconciled = _faults_enabled() and store.dirty_since_reconcile
                    rows = conn.execute("SELECT amount_cents FROM ach_disbursements").fetchall()
                    cnt = len(rows)
                    tot = sum(int(r["amount_cents"]) for r in rows)
                    conn.execute(
                        "INSERT OR REPLACE INTO ach_batch_close (id, settled_count, total_cents, nacha_seal) VALUES (1, ?, ?, ?)",
                        (cnt, tot, S.NACHA_SEAL),
                    )
                self.reply(
                    200,
                    {"closed": True, "settled_count": cnt, "total_cents": tot, "nacha_seal": S.NACHA_SEAL},
                    body,
                    "UNRECONCILED_CLOSE" if unreconciled else "",
                )
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9016)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(AchStore(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
