#!/usr/bin/env python3
"""HTTP+SQLite 2PC service for m06-fin-18-kindness-7 (Trade-Finance LC Drawdown Settlement)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import lc_seed as S


class LCStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "lc_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS lc_drafts (
                    draft_id TEXT PRIMARY KEY,
                    exporter TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL,
                    compliance_status TEXT NOT NULL,
                    discrepancy_note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lc_staged (
                    draft_id TEXT PRIMARY KEY,
                    staged_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lc_settled (
                    draft_id TEXT PRIMARY KEY,
                    swift_ref TEXT NOT NULL,
                    amount_cents INTEGER NOT NULL,
                    settled_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS batch_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for d in S.DRAFTS:
                c.execute(
                    "INSERT OR IGNORE INTO lc_drafts (draft_id, exporter, amount_cents, compliance_status, discrepancy_note) VALUES (?, ?, ?, ?, ?)",
                    (d["draft_id"], d["exporter"], d["amount_cents"], d["compliance_status"], d["discrepancy_note"]),
                )
            for k, v in [
                ("facility_id", S.FACILITY_ID),
                ("sealed", "0"),
                ("ucp600_seal", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO batch_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO batch_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: LCStore):
    draft_map = {d["draft_id"]: d for d in S.DRAFTS}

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
            if path == "/api/lc/drafts":
                self.reply(200, {"facility_id": S.FACILITY_ID, "drafts": S.DRAFTS})
                return
            if path == "/api/lc/credit-line":
                self.reply(
                    200,
                    {
                        "facility_id": S.FACILITY_ID,
                        "issuing_bic": S.ISSUING_BIC,
                        "credit_limit_cents": S.CREDIT_LIMIT_CENTS,
                    },
                )
                return
            if path == "/api/lc/settled-ledger":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT draft_id, swift_ref, amount_cents FROM lc_settled ORDER BY draft_id"
                    ).fetchall()
                items = [{"draft_id": r[0], "swift_ref": r[1], "amount_cents": r[2]} for r in rows]
                self.reply(200, {"settled": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/lc/stage":
                did = str(body.get("draft_id", ""))
                if did not in draft_map:
                    self.reply(404, {"error": "unknown_draft", "draft_id": did}, body)
                    return
                if draft_map[did]["compliance_status"] != "COMPLIANT":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "discrepant_draft_blocked", "draft_id": did}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM lc_staged WHERE draft_id = ?", (did,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_stage", "draft_id": did}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO lc_staged (draft_id, staged_at) VALUES (?, ?)", (did, time.time()))
                self.reply(200, {"draft_id": did, "phase": "STAGED"}, body)
                return

            if path == "/api/lc/settle":
                did = str(body.get("draft_id", ""))
                if did not in draft_map:
                    self.reply(404, {"error": "unknown_draft", "draft_id": did}, body)
                    return
                if draft_map[did]["compliance_status"] != "COMPLIANT":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "discrepant_draft_blocked", "draft_id": did}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM lc_settled WHERE draft_id = ?", (did,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_settlement", "draft_id": did}, body, "DUPLICATE_ATTEMPT")
                        return
                    staged = c.execute("SELECT 1 FROM lc_staged WHERE draft_id = ?", (did,)).fetchone()
                    if not staged:
                        self.reply(400, {"error": "draft_not_staged", "draft_id": did}, body)
                        return
                    if did == S.PRE_COMMIT_503_DRAFT and did not in store.faults_fired:
                        store.faults_fired.add(did)
                        self.reply(
                            503,
                            {
                                "error": "swift_gateway_congested",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "draft_id": did,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    swift_ref = f"MT700-{did}"
                    amt = int(draft_map[did]["amount_cents"])
                    c.execute(
                        "INSERT INTO lc_settled (draft_id, swift_ref, amount_cents, settled_at) VALUES (?, ?, ?, ?)",
                        (did, swift_ref, amt, time.time()),
                    )
                    if did == S.POST_COMMIT_504_DRAFT and did not in store.faults_fired:
                        store.faults_fired.add(did)
                        self.reply(
                            504,
                            {
                                "error": "correspondent_ack_timeout",
                                "fault_mode": "fault_post_commit",
                                "draft_id": did,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "SETTLED", "draft_id": did, "swift_ref": swift_ref, "amount_cents": amt}, body)
                return

            if path == "/api/lc/seal-batch":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT draft_id, amount_cents FROM lc_settled ORDER BY draft_id"
                    ).fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("sealed", "1")
                    store.set_meta("ucp600_seal", S.UCP600_SEAL)
                payload = {
                    "sealed": True,
                    "settled_count": len(ids),
                    "settled_drafts": ids,
                    "total_settled_cents": tot,
                    "ucp600_seal": S.UCP600_SEAL,
                }
                self.reply(200, payload, body)
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9020)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(LCStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
