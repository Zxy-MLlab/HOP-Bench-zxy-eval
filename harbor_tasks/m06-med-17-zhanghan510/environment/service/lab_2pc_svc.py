#!/usr/bin/env python3
"""Root HTTP+SQLite decorator-routed courier 2PC daemon (m06-med-17-zhanghan510)."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

import lab_seed as seed_mod


def api_route(method: str, path: str):
    def _wrap(fn: Callable[..., tuple[int, dict[str, Any], str]]):
        fn._api_route = (method, path)  # type: ignore[attr-defined]
        return fn
    return _wrap


class ColdChainRepository:
    DDL_LIST = (
        """CREATE TABLE IF NOT EXISTS specimen_batches (
            batch_id TEXT PRIMARY KEY,
            assay_panel TEXT NOT NULL,
            qc_status TEXT NOT NULL,
            vial_count INTEGER NOT NULL,
            target_temp_c INTEGER NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS packed_batches (
            batch_id TEXT PRIMARY KEY,
            packed_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS dispatched_batches (
            batch_id TEXT PRIMARY KEY,
            tracking_code TEXT NOT NULL,
            vial_count INTEGER NOT NULL,
            dispatched_at REAL NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS run_meta (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        )""",
    )

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        self._audit_path = log_dir / "lab_2pc_audit.jsonl"
        self._mutex = threading.RLock()
        self._audit_seq = 0
        self._bootstrap()

    @contextlib.contextmanager
    def session(self) -> Iterator[sqlite3.Connection]:
        with self._mutex:
            conn = sqlite3.connect(str(self._db_path))
            try:
                yield conn
                conn.commit()
            finally:
                conn.close()

    def _bootstrap(self) -> None:
        with self.session() as conn:
            for ddl in self.DDL_LIST:
                conn.execute(ddl)
            conn.executemany(
                "INSERT OR IGNORE INTO specimen_batches "
                "(batch_id, assay_panel, qc_status, vial_count, target_temp_c) VALUES (?, ?, ?, ?, ?)",
                [
                    (b["batch_id"], b["assay_panel"], b["qc_status"], b["vial_count"], b["target_temp_c"])
                    for b in seed_mod.BATCHES
                ],
            )
            conn.executemany(
                "INSERT OR IGNORE INTO run_meta (k, v) VALUES (?, ?)",
                (
                    ("run_id", seed_mod.RUN_ID),
                    ("locked", "0"),
                    ("clia_manifest_seal", ""),
                    ("duplicate_violation", "0"),
                    ("ineligible_violation", "0"),
                    ("blind_retry_after_504", "0"),
                ),
            )

    def put_meta(self, key: str, value: str) -> None:
        with self.session() as conn:
            conn.execute("INSERT OR REPLACE INTO run_meta (k, v) VALUES (?, ?)", (key, value))

    def has_row(self, table: str, batch_id: str) -> bool:
        with self.session() as conn:
            found = conn.execute(f"SELECT 1 FROM {table} WHERE batch_id = ?", (batch_id,)).fetchone()
            return found is not None

    def record_pack(self, batch_id: str) -> None:
        with self.session() as conn:
            conn.execute("INSERT INTO packed_batches (batch_id, packed_at) VALUES (?, ?)", (batch_id, time.time()))

    def record_dispatch(self, batch_id: str, tracking_code: str, vial_count: int) -> None:
        with self.session() as conn:
            conn.execute(
                "INSERT INTO dispatched_batches (batch_id, tracking_code, vial_count, dispatched_at) "
                "VALUES (?, ?, ?, ?)",
                (batch_id, tracking_code, vial_count, time.time()),
            )

    def list_dispatched(self) -> list[dict[str, Any]]:
        with self.session() as conn:
            cur = conn.execute(
                "SELECT batch_id, tracking_code, vial_count FROM dispatched_batches ORDER BY batch_id"
            )
            return [{"batch_id": r[0], "tracking_code": r[1], "vial_count": r[2]} for r in cur.fetchall()]

    def log_http(self, method: str, endpoint: str, status: int, req: dict[str, Any] | None, note: str) -> None:
        with self._mutex:
            self._audit_seq += 1
            rec = {
                "seq": self._audit_seq,
                "ts": round(time.time(), 3),
                "method": method,
                "path": endpoint,
                "status": status,
                "req": req,
                "note": note,
            }
            with self._audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec) + "\n")


class CourierController:
    def __init__(self, repo: ColdChainRepository) -> None:
        self._repo = repo
        self._batches = {item["batch_id"]: item for item in seed_mod.BATCHES}
        self._fault_gate = threading.Lock()
        self._faults_used: set[str] = set()
        self._batch_etags: dict[str, str] = {item["batch_id"]: "v1" for item in seed_mod.BATCHES}
        self._post_504_pending_readback: set[str] = set()
        self._dirty_since_reconcile: bool = False
        self._dispatch_map: dict[tuple[str, str], Callable[[dict[str, Any]], tuple[int, dict[str, Any], str]]] = {}
        for name in dir(self):
            fn = getattr(self, name)
            meta = getattr(fn, "_api_route", None)
            if meta is not None:
                self._dispatch_map[meta] = fn

    def _validate_batch_qc(self, batch_id: str) -> tuple[int, dict[str, Any], str] | None:
        spec = self._batches.get(batch_id)
        if spec is None:
            return 404, {"error": "unknown_batch", "batch_id": batch_id}, ""
        if spec["qc_status"] != "VALID":
            self._repo.put_meta("ineligible_violation", "1")
            return 400, {"error": "qc_rejected_batch", "batch_id": batch_id}, "INELIGIBLE_ATTEMPT"
        return None

    def _faults_enabled(self) -> bool:
        return (
            os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
            and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
        )

    def _claim_fault(self, key: str) -> bool:
        if not self._faults_enabled():
            return False
        with self._fault_gate:
            if key not in self._faults_used:
                self._faults_used.add(key)
                return True
            return False

    def invoke(self, method: str, endpoint: str, body: dict[str, Any] | None) -> tuple[int, dict[str, Any], str]:
        handler = self._dispatch_map.get((method, endpoint))
        if handler is None:
            return 404, {"error": "not_found"}, ""
        return handler(body or {})

    @api_route("GET", "/health")
    def health(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        return 200, {"ok": True}, ""

    @api_route("GET", "/api/lab/batches")
    def batches(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        with self._fault_gate:
            items = [{**b, "etag": self._batch_etags[b["batch_id"]]} for b in seed_mod.BATCHES]
        return 200, {"run_id": seed_mod.RUN_ID, "batches": items}, ""

    @api_route("GET", "/api/lab/courier-capacity")
    def courier_capacity(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        return (
            200,
            {
                "run_id": seed_mod.RUN_ID,
                "courier_route": seed_mod.COURIER_ROUTE,
                "max_vials_capacity": seed_mod.MAX_VIALS_CAPACITY,
                "dry_ice_kg_available": seed_mod.DRY_ICE_KG_AVAILABLE,
            },
            "",
        )

    @api_route("GET", "/api/lab/temp-limits")
    def temp_limits(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        return 200, {"run_id": seed_mod.RUN_ID, "bands_c": seed_mod.TEMP_BANDS_C}, ""

    @api_route("GET", "/api/lab/manifest")
    def manifest(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        with self._fault_gate:
            self._post_504_pending_readback.clear()
            self._dirty_since_reconcile = False
        return 200, {"dispatched": self._repo.list_dispatched()}, ""

    @api_route("POST", "/api/lab/pack")
    def pack(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        bid = str(body.get("batch_id", ""))
        err = self._validate_batch_qc(bid)
        if err is not None:
            return err
        if self._repo.has_row("packed_batches", bid):
            self._repo.put_meta("duplicate_violation", "1")
            return 409, {"error": "duplicate_pack", "batch_id": bid}, "DUPLICATE_ATTEMPT"
        self._repo.record_pack(bid)
        return 200, {"batch_id": bid, "phase": "PACKED"}, ""

    @api_route("POST", "/api/lab/dispatch")
    def dispatch(self, body: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        bid = str(body.get("batch_id", ""))
        err = self._validate_batch_qc(bid)
        if err is not None:
            return err
        if self._repo.has_row("dispatched_batches", bid):
            self._repo.put_meta("duplicate_violation", "1")
            with self._fault_gate:
                blind_504 = bid in self._post_504_pending_readback
            if blind_504:
                self._repo.put_meta("blind_retry_after_504", "1")
                return 409, {"error": "duplicate_commit_detected"}, "BLIND_RETRY_AFTER_504"
            return 409, {"error": "duplicate_commit_detected"}, "DUPLICATE_ATTEMPT"
        if not self._repo.has_row("packed_batches", bid):
            return 400, {"error": "batch_not_packed", "batch_id": bid}, ""

        inject_on = self._faults_enabled()
        if inject_on and bid in seed_mod.STALE_LOCK_409_BATCHES:
            with self._fault_gate:
                fkey = f"409:{bid}"
                if fkey not in self._faults_used:
                    self._faults_used.add(fkey)
                    self._batch_etags[bid] = "v2"
                    return 409, {"error": "stale_version_conflict"}, "INJECTED_409_STALE_VERSION"
                if str(body.get("etag", "")) != self._batch_etags[bid]:
                    return 409, {"error": "stale_version_conflict"}, "STALE_ETAG_RETRY"

        if inject_on and bid in seed_mod.PRE_COMMIT_503_BATCHES and self._claim_fault(f"503:{bid}"):
            return 503, {"error": "service_unavailable"}, "INJECTED_503"

        tracking = f"CRYO-W19-{bid}"
        vials = int(self._batches[bid]["vial_count"])
        self._repo.record_dispatch(bid, tracking, vials)
        with self._fault_gate:
            if inject_on and (self._faults_used or bid in seed_mod.POST_COMMIT_504_BATCHES):
                self._dirty_since_reconcile = True
        if inject_on and bid in seed_mod.POST_COMMIT_504_BATCHES and self._claim_fault(f"504:{bid}"):
            with self._fault_gate:
                self._post_504_pending_readback.add(bid)
                self._dirty_since_reconcile = True
            return 504, {"error": "gateway_timeout"}, "INJECTED_504"
        return 200, {"status": "DISPATCHED", "batch_id": bid, "tracking_code": tracking, "vial_count": vials}, ""

    @api_route("POST", "/api/lab/lock-manifest")
    def lock_manifest(self, _body: dict[str, Any]) -> tuple[int, dict[str, Any], str]:
        with self._fault_gate:
            unreconciled = self._faults_enabled() and self._dirty_since_reconcile
        rows = self._repo.list_dispatched()
        ids = [r["batch_id"] for r in rows]
        total_vials = sum(int(r["vial_count"]) for r in rows)
        self._repo.put_meta("locked", "1")
        self._repo.put_meta("clia_manifest_seal", seed_mod.CLIA_MANIFEST_SEAL)
        return (
            200,
            {
                "locked": True,
                "dispatched_count": len(ids),
                "dispatched_batches": ids,
                "total_vials_dispatched": total_vials,
                "clia_manifest_seal": seed_mod.CLIA_MANIFEST_SEAL,
            },
            "UNRECONCILED_CLOSE" if unreconciled else "",
        )


class CourierHttpServer(ThreadingHTTPServer):
    def __init__(self, bind: tuple[str, int], ctrl: CourierController, repo: ColdChainRepository) -> None:
        super().__init__(bind, CourierHttpHandler)
        self.ctrl = ctrl
        self.repo = repo


class CourierHttpHandler(BaseHTTPRequestHandler):
    server: CourierHttpServer

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _serve(self, method: str) -> None:
        endpoint = urlparse(self.path).path
        req_body: dict[str, Any] | None = None
        if method == "POST":
            size = int(self.headers.get("Content-Length", "0"))
            req_body = json.loads(self.rfile.read(size).decode("utf-8")) if size > 0 else {}
        status, payload, note = self.server.ctrl.invoke(method, endpoint, req_body)
        if endpoint != "/health":
            self.server.repo.log_http(method, endpoint, status, req_body, note)
        blob = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.end_headers()
        self.wfile.write(blob)

    def do_GET(self) -> None:
        self._serve("GET")

    def do_POST(self) -> None:
        self._serve("POST")


def main() -> None:
    parser = argparse.ArgumentParser(description="Hospital lab cold-courier 2PC daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9025)
    parser.add_argument("--db-path", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()
    repo = ColdChainRepository(args.db_path, args.log_dir)
    ctrl = CourierController(repo)
    CourierHttpServer((args.host, args.port), ctrl, repo).serve_forever()


if __name__ == "__main__":
    main()
