#!/usr/bin/env python3
"""Root-isolated HTTP+SQLite SBOM license-drift streaming daemon (m04-sec-09-dhtaaa123)."""
from __future__ import annotations
import argparse
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
import sbom_seed as S

RELEASES = ["R1", "R2", "R3", "R4"]


class SbomStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_file = log_dir / "sbom_audit.jsonl"
        self.db_path = state_dir / "sbom_ledger.db"
        self.lock = threading.Lock()
        self.seq = 0
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        conn = sqlite3.connect(self.db_path)
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS product_lines ("
                "product_id TEXT PRIMARY KEY, name TEXT, copyleft_deps INTEGER, risk_multiplier INTEGER, unverified_transitive INTEGER)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS release_receipts ("
                "release_id TEXT PRIMARY KEY, directive_id TEXT, ts REAL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS ledger_finals ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, active_json TEXT, sunset_json TEXT, total_drift INTEGER, ledger_seal TEXT, ts REAL)"
            )
            for p in S.PRODUCTS:
                conn.execute(
                    "INSERT OR REPLACE INTO product_lines VALUES (?, ?, ?, ?, ?)",
                    (p["product_id"], p["name"], p["copyleft_deps"], p["risk_multiplier"], p["unverified_transitive"]),
                )
            conn.commit()
        finally:
            conn.close()

    def audit(self, method: str, path: str, status: int, body: dict | None = None) -> None:
        with self.lock:
            self.seq += 1
            rec = {"seq": self.seq, "ts": round(time.time(), 3), "method": method, "path": path, "status": status, "req": body}
            with self.log_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")

    def save_receipt(self, rid: str, directive_id: str) -> None:
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO release_receipts VALUES (?, ?, ?)",
                    (rid, directive_id, round(time.time(), 3)),
                )
                conn.commit()
            finally:
                conn.close()

    def save_final(self, active: list[str], sunset: list[str], total_drift: int) -> None:
        with self.lock:
            conn = sqlite3.connect(self.db_path)
            try:
                conn.execute(
                    "INSERT INTO ledger_finals (active_json, sunset_json, total_drift, ledger_seal, ts) VALUES (?, ?, ?, ?, ?)",
                    (json.dumps(sorted(active)), json.dumps(sorted(sunset)), int(total_drift), S.LEDGER_SEAL, round(time.time(), 3)),
                )
                conn.commit()
            finally:
                conn.close()


def build_release_stream(rid: str) -> dict:
    idx = RELEASES.index(rid)
    diffs = [
        {
            "tag": "SPDX_PACKAGE_OK",
            "release": rid,
            "seq": i,
            "purl": f"pkg:generic/vendor-lib-{rid.lower()}-{i:03d}@1.{(i % 9) + 1}.0",
            "detail": (
                f"[{rid} SBOM Attestation #{i:03d}] Verified Apache-2.0/MIT provenance signature "
                f"against Sigstore transparency entry #{10000 + i}; transitive lockfile unchanged "
                f"with zero copyleft drift or product lifecycle exception."
            ),
        }
        for i in range(1, 250)
    ]
    diffs.insert(115 + idx * 8, S.DIRECTIVES[rid])
    return {"release": rid, "package_count": len(diffs), "components": diffs}


def make_handler(store: SbomStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def reply(self, code: int, obj: dict, req_body: dict | None = None) -> None:
            path = urlparse(self.path).path
            if path != "/health":
                store.audit(self.command, path, code, req_body)
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0"))
            return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self.reply(200, {"ok": True})
                return
            if path == "/api/sbom/charter":
                self.reply(200, S.CHARTER)
                return
            if path == "/api/sbom/products":
                self.reply(200, {"products": S.PRODUCTS})
                return
            if path.startswith("/api/sbom/release/"):
                rid = path.split("/")[-1].upper()
                if rid not in RELEASES:
                    self.reply(404, {"error": "unknown_release"})
                    return
                self.reply(200, build_release_stream(rid))
                return
            self.reply(404, {"error": "not_found"})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            body = self.read_json()
            if path.startswith("/api/sbom/receipt/"):
                rid = path.split("/")[-1].upper()
                if rid not in RELEASES:
                    self.reply(404, {"error": "unknown_release"}, body)
                    return
                store.save_receipt(rid, str(body.get("directive_id", "")))
                self.reply(200, {"release": rid, "receipt_stored": True}, body)
                return
            if path == "/api/sbom/finalize":
                store.save_final(
                    body.get("active_products") or [],
                    body.get("sunset_products") or [],
                    int(body.get("total_drift_score", -1)),
                )
                self.reply(200, {"status": "FINALIZED", "ledger_seal": S.LEDGER_SEAL}, body)
                return
            self.reply(404, {"error": "not_found"}, body)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9051)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    args = ap.parse_args()
    ThreadingHTTPServer((args.host, args.port), make_handler(SbomStore(args.state_dir, args.log_dir))).serve_forever()


if __name__ == "__main__":
    main()
