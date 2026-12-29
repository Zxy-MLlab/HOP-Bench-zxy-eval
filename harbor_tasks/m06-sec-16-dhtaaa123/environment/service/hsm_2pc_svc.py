#!/usr/bin/env python3
"""Root 2PC daemon for m06-sec-16-dhtaaa123 (Hardware HSM Secret-Backup Escrow Seal)."""
from __future__ import annotations

import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import hsm_seed as S


class HsmStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_file = log_dir / "hsm_2pc_audit.jsonl"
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
                CREATE TABLE IF NOT EXISTS key_shards (
                    shard_id TEXT PRIMARY KEY,
                    key_label TEXT NOT NULL,
                    attestation_state TEXT NOT NULL,
                    weight_bits INTEGER NOT NULL,
                    slot INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wrapped_shards (
                    shard_id TEXT PRIMARY KEY,
                    wrapped_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sealed_escrow (
                    shard_id TEXT PRIMARY KEY,
                    escrow_receipt TEXT NOT NULL,
                    weight_bits INTEGER NOT NULL,
                    sealed_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS ceremony_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            for sh in S.SHARDS:
                c.execute(
                    "INSERT OR IGNORE INTO key_shards (shard_id, key_label, attestation_state, weight_bits, slot) VALUES (?, ?, ?, ?, ?)",
                    (sh["shard_id"], sh["key_label"], sh["attestation_state"], sh["weight_bits"], sh["slot"]),
                )
            for k, v in [
                ("ceremony_id", S.CEREMONY_ID),
                ("closed", "0"),
                ("ceremony_digest", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
            ]:
                c.execute("INSERT OR IGNORE INTO ceremony_meta (k, v) VALUES (?, ?)", (k, v))

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as c:
            c.execute("INSERT OR REPLACE INTO ceremony_meta (k, v) VALUES (?, ?)", (k, v))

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


def make_handler(store: HsmStore):
    shard_map = {sh["shard_id"]: sh for sh in S.SHARDS}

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
            if path == "/api/hsm/shards":
                self.reply(200, {"ceremony_id": S.CEREMONY_ID, "vault_cluster": S.VAULT_CLUSTER, "shards": S.SHARDS})
                return
            if path == "/api/hsm/quorum-status":
                self.reply(200, {"quorum_required": "3-of-5", "officers_present": 3, "quorum_met": True})
                return
            if path == "/api/hsm/firmware-attest":
                self.reply(200, {"fips_level": 3, "firmware_version": "7.8.4-L3", "attestation_valid": True})
                return
            if path == "/api/hsm/escrow-slots":
                self.reply(200, {"available_slots": [1, 2, 4, 5, 6, 8], "tamper_mesh": "INTACT"})
                return
            if path == "/api/hsm/escrow-ledger":
                with store.lock, store._conn() as c:
                    rows = c.execute(
                        "SELECT shard_id, escrow_receipt, weight_bits FROM sealed_escrow ORDER BY shard_id"
                    ).fetchall()
                items = [{"shard_id": r[0], "escrow_receipt": r[1], "weight_bits": r[2]} for r in rows]
                self.reply(200, {"sealed": items})
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()

            if path == "/api/hsm/wrap":
                sid = str(body.get("shard_id", ""))
                if sid not in shard_map:
                    self.reply(404, {"error": "unknown_shard", "shard_id": sid}, body)
                    return
                if shard_map[sid]["attestation_state"] != "ATTESTED":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "unverified_checksum_shard", "shard_id": sid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    exists = c.execute("SELECT 1 FROM wrapped_shards WHERE shard_id = ?", (sid,)).fetchone()
                    if exists:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_wrap", "shard_id": sid}, body, "DUPLICATE_ATTEMPT")
                        return
                    c.execute("INSERT INTO wrapped_shards (shard_id, wrapped_at) VALUES (?, ?)", (sid, time.time()))
                self.reply(200, {"shard_id": sid, "phase": "WRAPPED"}, body)
                return

            if path == "/api/hsm/seal":
                sid = str(body.get("shard_id", ""))
                if sid not in shard_map:
                    self.reply(404, {"error": "unknown_shard", "shard_id": sid}, body)
                    return
                if shard_map[sid]["attestation_state"] != "ATTESTED":
                    with store.lock:
                        store.set_meta("ineligible_violation", "1")
                    self.reply(400, {"error": "unverified_checksum_shard", "shard_id": sid}, body, "INELIGIBLE_ATTEMPT")
                    return
                with store.lock, store._conn() as c:
                    already = c.execute("SELECT 1 FROM sealed_escrow WHERE shard_id = ?", (sid,)).fetchone()
                    if already:
                        store.set_meta("duplicate_violation", "1")
                        self.reply(409, {"error": "duplicate_seal", "shard_id": sid}, body, "DUPLICATE_ATTEMPT")
                        return
                    wrapped = c.execute("SELECT 1 FROM wrapped_shards WHERE shard_id = ?", (sid,)).fetchone()
                    if not wrapped:
                        self.reply(400, {"error": "shard_not_wrapped", "shard_id": sid}, body)
                        return
                    if sid == S.PRE_COMMIT_503_SHARD and sid not in store.faults_fired:
                        store.faults_fired.add(sid)
                        self.reply(
                            503,
                            {
                                "error": "hsm_partition_busy",
                                "fault_mode": "fault_pre_commit",
                                "committed": False,
                                "shard_id": sid,
                            },
                            body,
                            "INJECTED_503",
                        )
                        return
                    receipt = f"HSM-SEAL-{sid}-9029"
                    bits = int(shard_map[sid]["weight_bits"])
                    c.execute(
                        "INSERT INTO sealed_escrow (shard_id, escrow_receipt, weight_bits, sealed_at) VALUES (?, ?, ?, ?)",
                        (sid, receipt, bits, time.time()),
                    )
                    if sid == S.POST_COMMIT_504_SHARD and sid not in store.faults_fired:
                        store.faults_fired.add(sid)
                        self.reply(
                            504,
                            {
                                "error": "smartcard_ack_timeout",
                                "fault_mode": "fault_post_commit",
                                "shard_id": sid,
                            },
                            body,
                            "INJECTED_504",
                        )
                        return
                self.reply(200, {"status": "SEALED", "shard_id": sid, "escrow_receipt": receipt, "weight_bits": bits}, body)
                return

            if path == "/api/hsm/close-ceremony":
                with store.lock, store._conn() as c:
                    rows = c.execute("SELECT shard_id, weight_bits FROM sealed_escrow ORDER BY shard_id").fetchall()
                    ids = [r[0] for r in rows]
                    tot = sum(int(r[1]) for r in rows)
                    store.set_meta("closed", "1")
                    store.set_meta("ceremony_digest", S.CEREMONY_DIGEST)
                self.reply(
                    200,
                    {
                        "closed": True,
                        "sealed_count": len(ids),
                        "sealed_shards": ids,
                        "total_sealed_bits": tot,
                        "ceremony_digest": S.CEREMONY_DIGEST,
                    },
                    body,
                )
                return

            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9029)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), make_handler(HsmStore(a.db_path, a.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
