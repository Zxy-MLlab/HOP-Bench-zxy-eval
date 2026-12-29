#!/usr/bin/env python3
"""Root-isolated Merchant Acquiring Chargeback Refund 2PC HTTP+SQLite service (m06-fin-14-dhtaaa123)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import cbk_seed as S


class CbkStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.db_path = state_dir / "chargeback_2pc.db"
        self.log_file = log_dir / "cbk_2pc_audit.jsonl"
        self.lock = threading.RLock()
        self.seq = 0
        self.cases = {c["case_id"]: c for c in S.CASES}
        self.faults_fired: set[str] = set()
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
                CREATE TABLE IF NOT EXISTS cbk_holds (
                    case_id TEXT PRIMARY KEY,
                    hold_token TEXT NOT NULL,
                    refund_cents INTEGER NOT NULL,
                    status TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cbk_refunds (
                    case_id TEXT PRIMARY KEY,
                    hold_token TEXT NOT NULL,
                    arn_code TEXT NOT NULL,
                    refund_cents INTEGER NOT NULL,
                    merchant_id TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS cbk_settlement_seal (
                    id INTEGER PRIMARY KEY CHECK(id = 1),
                    refund_count INTEGER NOT NULL,
                    total_refund_cents INTEGER NOT NULL,
                    network_digest TEXT NOT NULL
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


def make_handler(store: CbkStore):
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
            if path == "/api/cbk/cases":
                self.reply(200, {"cases": S.CASES})
                return
            if path == "/api/cbk/reserve":
                self.reply(200, {"acquirer_bin": S.ACQUIRER_BIN, "reserve_cents": S.RESERVE_CENTS})
                return
            if path == "/api/cbk/refunds":
                with store._conn() as conn:
                    rows = conn.execute(
                        "SELECT case_id, hold_token, arn_code, refund_cents, merchant_id FROM cbk_refunds ORDER BY case_id"
                    ).fetchall()
                self.reply(200, {"refunds": [dict(r) for r in rows]})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/cbk/hold":
                cid = str(body.get("case_id", ""))
                if cid not in store.cases:
                    self.reply(404, {"error": "unknown_case", "case_id": cid}, body)
                    return
                case = store.cases[cid]
                if case["status"] != "APPROVED":
                    self.reply(400, {"error": "disputed_case_ineligible", "case_id": cid}, body, "INELIGIBLE_ATTEMPT")
                    return
                tok = f"HLD-{cid}"
                with store.lock, store._conn() as conn:
                    if conn.execute("SELECT 1 FROM cbk_holds WHERE case_id=?", (cid,)).fetchone():
                        self.reply(409, {"error": "duplicate_hold", "case_id": cid}, body, "DUPLICATE_ATTEMPT")
                        return
                    conn.execute(
                        "INSERT INTO cbk_holds (case_id, hold_token, refund_cents, status) VALUES (?, ?, ?, 'HELD')",
                        (cid, tok, case["refund_cents"]),
                    )
                self.reply(200, {"case_id": cid, "hold_token": tok, "status": "HELD"}, body)
                return

            if path == "/api/cbk/refund":
                cid = str(body.get("case_id", ""))
                tok = str(body.get("hold_token", ""))
                if cid not in store.cases:
                    self.reply(404, {"error": "unknown_case", "case_id": cid}, body)
                    return
                case = store.cases[cid]
                if case["status"] != "APPROVED":
                    self.reply(400, {"error": "disputed_case_ineligible", "case_id": cid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as conn:
                    if conn.execute("SELECT 1 FROM cbk_refunds WHERE case_id=?", (cid,)).fetchone():
                        self.reply(409, {"error": "duplicate_refund", "case_id": cid}, body, "DUPLICATE_ATTEMPT")
                        return
                    hold = conn.execute("SELECT hold_token FROM cbk_holds WHERE case_id=?", (cid,)).fetchone()
                    if not hold or hold["hold_token"] != tok:
                        self.reply(400, {"error": "missing_or_invalid_hold", "case_id": cid}, body)
                        return
                    if cid == S.PRE_COMMIT_503_CASE and cid not in store.faults_fired:
                        store.faults_fired.add(cid)
                        self.reply(
                            503,
                            {"error": "card_switch_busy", "fault_mode": "fault_pre_commit", "committed": False, "case_id": cid},
                            body,
                            "INJECTED_503",
                        )
                        return
                    arn = f"ARN-{cid}"
                    conn.execute(
                        "INSERT INTO cbk_refunds (case_id, hold_token, arn_code, refund_cents, merchant_id) VALUES (?, ?, ?, ?, ?)",
                        (cid, tok, arn, case["refund_cents"], case["merchant_id"]),
                    )
                    conn.execute("UPDATE cbk_holds SET status='REFUNDED' WHERE case_id=?", (cid,))
                    if cid == S.POST_COMMIT_504_CASE and cid not in store.faults_fired:
                        store.faults_fired.add(cid)
                        self.reply(
                            504,
                            {"error": "acquirer_gateway_timeout", "fault_mode": "fault_post_commit", "case_id": cid},
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(
                    200,
                    {"status": "REFUNDED", "case_id": cid, "hold_token": tok, "arn_code": arn, "refund_cents": case["refund_cents"]},
                    body,
                )
                return

            if path == "/api/cbk/seal":
                with store.lock, store._conn() as conn:
                    rows = conn.execute("SELECT refund_cents FROM cbk_refunds").fetchall()
                    cnt = len(rows)
                    tot = sum(int(r["refund_cents"]) for r in rows)
                    conn.execute(
                        "INSERT OR REPLACE INTO cbk_settlement_seal (id, refund_count, total_refund_cents, network_digest) VALUES (1, ?, ?, ?)",
                        (cnt, tot, S.NETWORK_DIGEST),
                    )
                self.reply(200, {"sealed": True, "refund_count": cnt, "total_refund_cents": tot, "network_digest": S.NETWORK_DIGEST}, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9018)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(CbkStore(a.state_dir, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
