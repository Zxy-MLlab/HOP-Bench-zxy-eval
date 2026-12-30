#!/usr/bin/env python3
"""Root-isolated actor-persisted SBOM license-drift streaming daemon (m04-sec-09-dhtaaa123)."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import queue
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import sbom_seed as seed_mod


class LedgerWriteActor:
    """Dedicated single-writer background thread serializing SQLite and JSONL writes."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_file = state_dir / "sbom_ledger.db"
        self._audit_file = log_dir / "sbom_audit.jsonl"
        self._inbox: queue.Queue[tuple[Callable[[sqlite3.Connection], Any], concurrent.futures.Future[Any]]] = queue.Queue()
        self._seq = 0
        self._worker = threading.Thread(target=self._run_loop, name="sbom-ledger-actor", daemon=True)
        self._worker.start()
        self.submit(self._bootstrap)

    def _run_loop(self) -> None:
        conn = sqlite3.connect(self._db_file)
        try:
            while True:
                task_fn, fut = self._inbox.get()
                try:
                    outcome = task_fn(conn)
                    fut.set_result(outcome)
                except BaseException as exc:
                    fut.set_exception(exc)
        finally:
            conn.close()

    def submit(self, task_fn: Callable[[sqlite3.Connection], Any]) -> Any:
        fut: concurrent.futures.Future[Any] = concurrent.futures.Future()
        self._inbox.put((task_fn, fut))
        return fut.result()

    def _bootstrap(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS product_lines (
                product_id TEXT PRIMARY KEY,
                name TEXT,
                copyleft_deps INTEGER,
                risk_multiplier INTEGER,
                unverified_transitive INTEGER
            );
            CREATE TABLE IF NOT EXISTS release_receipts (
                release_id TEXT PRIMARY KEY,
                directive_id TEXT,
                ts REAL
            );
            CREATE TABLE IF NOT EXISTS ledger_finals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                active_json TEXT,
                sunset_json TEXT,
                total_drift INTEGER,
                ledger_seal TEXT,
                ts REAL
            );
            """
        )
        conn.executemany(
            "INSERT OR REPLACE INTO product_lines VALUES (?, ?, ?, ?, ?)",
            [
                (
                    prod["product_id"],
                    prod["name"],
                    prod["copyleft_deps"],
                    prod["risk_multiplier"],
                    prod["unverified_transitive"],
                )
                for prod in seed_mod.PRODUCTS
            ],
        )
        conn.commit()

    def record_audit(self, method: str, endpoint: str, status: int, req_body: dict[str, Any] | None) -> None:
        def _write(_conn: sqlite3.Connection) -> None:
            self._seq += 1
            row = {
                "seq": self._seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": endpoint,
                "status": status,
                "req": req_body,
            }
            with self._audit_file.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")

        self.submit(_write)

    def store_receipt(self, release_id: str, directive_id: str) -> None:
        stamp = round(time.time(), 3)

        def _write(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT OR REPLACE INTO release_receipts VALUES (?, ?, ?)",
                (release_id, directive_id, stamp),
            )
            conn.commit()

        self.submit(_write)

    def store_final(self, active: list[str], sunset: list[str], total_drift: int) -> None:
        stamp = round(time.time(), 3)
        active_s = json.dumps(sorted(active))
        sunset_s = json.dumps(sorted(sunset))
        drift_i = int(total_drift)

        def _write(conn: sqlite3.Connection) -> None:
            conn.execute(
                "INSERT INTO ledger_finals (active_json, sunset_json, total_drift, ledger_seal, ts) "
                "VALUES (?, ?, ?, ?, ?)",
                (active_s, sunset_s, drift_i, seed_mod.LEDGER_SEAL, stamp),
            )
            conn.commit()

        self.submit(_write)


def endpoint(method: str, prefix: str, *, exact: bool = True):
    def _decorate(fn: Callable[..., tuple[int, dict[str, Any]]]):
        fn._route_meta = (method, prefix, exact)  # type: ignore[attr-defined]
        return fn
    return _decorate


class SbomController:
    def __init__(self, actor: LedgerWriteActor) -> None:
        self._actor = actor
        self._releases = tuple(seed_mod.CHARTER["releases"])
        self._handlers: list[tuple[str, str, bool, Callable[..., tuple[int, dict[str, Any]]]]] = []
        for attr_name in dir(self):
            member = getattr(self, attr_name)
            meta = getattr(member, "_route_meta", None)
            if meta is not None:
                self._handlers.append((meta[0], meta[1], meta[2], member))

    def handle(self, method: str, path: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        for h_method, prefix, exact, handler in self._handlers:
            if h_method != method:
                continue
            if exact and path == prefix:
                return handler(path, body)
            if not exact and path.startswith(prefix):
                return handler(path, body)
        return 404, {"error": "not_found"}

    @endpoint("GET", "/health", exact=True)
    def get_health(self, _path: str, _body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        return 200, {"ok": True}

    @endpoint("GET", "/api/sbom/charter", exact=True)
    def get_charter(self, _path: str, _body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        return 200, seed_mod.CHARTER

    @endpoint("GET", "/api/sbom/products", exact=True)
    def get_products(self, _path: str, _body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        return 200, {"products": seed_mod.PRODUCTS}

    @endpoint("GET", "/api/sbom/release/", exact=False)
    def get_release(self, path: str, _body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        rid = path.rsplit("/", 1)[-1].upper()
        if rid not in self._releases:
            return 404, {"error": "unknown_release"}
        idx = self._releases.index(rid)
        diffs: list[dict[str, Any]] = []
        for seq in range(1, 250):
            diffs.append(
                {
                    "tag": "SPDX_PACKAGE_OK",
                    "release": rid,
                    "seq": seq,
                    "purl": f"pkg:generic/vendor-lib-{rid.lower()}-{seq:03d}@1.{(seq % 9) + 1}.0",
                    "detail": (
                        f"[{rid} SBOM Attestation #{seq:03d}] Verified Apache-2.0/MIT provenance signature "
                        f"against Sigstore transparency entry #{10000 + seq}; transitive lockfile unchanged "
                        "with zero copyleft drift or product lifecycle exception."
                    ),
                }
            )
        diffs.insert(115 + idx * 8, seed_mod.DIRECTIVES[rid])
        return 200, {"release": rid, "package_count": len(diffs), "components": diffs}

    @endpoint("POST", "/api/sbom/receipt/", exact=False)
    def post_receipt(self, path: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        rid = path.rsplit("/", 1)[-1].upper()
        if rid not in self._releases:
            return 404, {"error": "unknown_release"}
        data = body or {}
        self._actor.store_receipt(rid, str(data.get("directive_id", "")))
        return 200, {"release": rid, "receipt_stored": True}

    @endpoint("POST", "/api/sbom/finalize", exact=True)
    def post_finalize(self, _path: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any]]:
        data = body or {}
        self._actor.store_final(
            data.get("active_products") or [],
            data.get("sunset_products") or [],
            int(data.get("total_drift_score", -1)),
        )
        return 200, {"status": "FINALIZED", "ledger_seal": seed_mod.LEDGER_SEAL}


class SbomServer(ThreadingHTTPServer):
    def __init__(self, bind: tuple[str, int], controller: SbomController, actor: LedgerWriteActor) -> None:
        super().__init__(bind, SbomHttpHandler)
        self.controller = controller
        self.actor = actor


class SbomHttpHandler(BaseHTTPRequestHandler):
    server: SbomServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _process(self, method: str) -> None:
        path = urlparse(self.path).path
        req_body: dict[str, Any] | None = None
        if method == "POST":
            length = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
        status, payload = self.server.controller.handle(method, path, req_body)
        if path != "/health":
            self.server.actor.record_audit(method, path, status, req_body)
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self._process("GET")

    def do_POST(self) -> None:
        self._process("POST")


def main() -> None:
    parser = argparse.ArgumentParser(description="SBOM license-drift streaming daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9051)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    opts = parser.parse_args()
    actor = LedgerWriteActor(opts.state_dir, opts.log_dir)
    controller = SbomController(actor)
    SbomServer((opts.host, opts.port), controller, actor).serve_forever()


if __name__ == "__main__":
    main()
