#!/usr/bin/env python3
"""Root-owned HTTP+SQLite daemon for CDN Edge TLS Certificate Rollout & Probe Verification Gate."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from tls_data import CERT_BUNDLE, EDGE_POPS, ROLLOUT_SPEC, STALE_POP_DIAG, compute_rollout_digest

LOCK = threading.Lock()
POP_MAP = {p["pop_id"]: p for p in EDGE_POPS}


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class TlsRolloutStore:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "audit.jsonl"
        self.workspace = workspace
        self.seq = 0
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS rollout_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pop_tls_state (
                    pop_id TEXT PRIMARY KEY,
                    region TEXT NOT NULL,
                    city TEXT NOT NULL,
                    served_serial TEXT NOT NULL,
                    ocsp_staple_id TEXT,
                    staged INTEGER NOT NULL DEFAULT 0,
                    repushed INTEGER NOT NULL DEFAULT 0,
                    ticket_id TEXT
                )
                """
            )
            count = conn.execute("SELECT COUNT(*) FROM pop_tls_state").fetchone()[0]
            if count == 0:
                conn.executemany(
                    """
                    INSERT INTO pop_tls_state
                    (pop_id, region, city, served_serial, ocsp_staple_id, staged, repushed, ticket_id)
                    VALUES (?, ?, ?, ?, NULL, 0, 0, NULL)
                    """,
                    [(p["pop_id"], p["region"], p["city"], p["served_serial"]) for p in EDGE_POPS],
                )
            defaults = {
                "bundle_verified": "0",
                "manifest_staged": "0",
                "deployed": "0",
                "probe_initial_done": "0",
                "diag_inspected": "0",
                "repushed": "0",
                "probe_verified": "0",
                "preseal_audit_passed": "0",
                "finalized": "0",
                "rollout_digest": "",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO rollout_meta (k, v) VALUES (?, ?)", (k, v))

    def get_meta(self) -> dict[str, str]:
        with self._conn() as conn:
            return dict(conn.execute("SELECT k, v FROM rollout_meta").fetchall())

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)", (k, v))

    def get_pops(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT pop_id, region, city, served_serial, ocsp_staple_id, staged, repushed, ticket_id
                FROM pop_tls_state ORDER BY pop_id
                """
            ).fetchall()
        return [
            {
                "pop_id": r[0],
                "region": r[1],
                "city": r[2],
                "served_serial": r[3],
                "ocsp_staple_id": r[4],
                "staged": bool(r[5]),
                "repushed": bool(r[6]),
                "ticket_id": r[7],
            }
            for r in rows
        ]

    def log_event(self, method: str, path: str, status: int, detail: dict | None = None) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "ts": utc_now(),
            "method": method,
            "path": path,
            "status": status,
            "detail": detail or {},
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")


def make_handler(store: TlsRolloutStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def _send(self, code: int, payload: dict, log_path: str | None = None, detail: dict | None = None) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            if log_path is not None:
                store.log_event(self.command, log_path, code, detail)

        def _read_json(self) -> dict | None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                obj = json.loads(raw.decode("utf-8"))
                return obj if isinstance(obj, dict) else None
            except Exception:
                return None

        def do_GET(self) -> None:
            route = urlparse(self.path).path
            if route == "/health":
                self._send(200, {"ok": True, "service": "cdn_tls"})
                return

            with LOCK:
                meta = store.get_meta()
                pops = store.get_pops()

                if route == "/v1/spec":
                    self._send(200, ROLLOUT_SPEC, route)
                    return

                if route == "/v1/pops":
                    self._send(200, {"pops": pops, "count": len(pops)}, route)
                    return

                if route == "/v1/bundle":
                    self._send(200, CERT_BUNDLE, route)
                    return

                if route == "/v1/status":
                    self._send(200, {"meta": meta, "pops": pops}, route)
                    return

                if route == "/v1/probe-readback":
                    if meta.get("deployed") != "1":
                        self._send(409, {"error": "TLS chain has not been deployed yet"}, route)
                        return
                    stale = [
                        {
                            "pop_id": p["pop_id"],
                            "region": p["region"],
                            "observed_serial": p["served_serial"],
                            "expected_serial": CERT_BUNDLE["cert_serial"],
                        }
                        for p in pops
                        if p["served_serial"] != CERT_BUNDLE["cert_serial"]
                    ]
                    if stale:
                        store.set_meta("probe_initial_done", "1")
                        self._send(
                            200,
                            {
                                "probe_status": "STALE_POP_DETECTED",
                                "stale_pops": stale,
                                "current_count": len(pops) - len(stale),
                                "total_pops": len(pops),
                            },
                            route,
                            {"probe_status": "STALE_POP_DETECTED"},
                        )
                    else:
                        store.set_meta("probe_verified", "1")
                        self._send(
                            200,
                            {
                                "probe_status": "ALL_POPS_CURRENT",
                                "stale_pops": [],
                                "current_count": len(pops),
                                "total_pops": len(pops),
                            },
                            route,
                            {"probe_status": "ALL_POPS_CURRENT"},
                        )
                    return

                if route.startswith("/v1/pops/") and route.endswith("/diag"):
                    parts = route.split("/")
                    if len(parts) == 5:
                        pid = parts[3]
                        if pid not in POP_MAP:
                            self._send(404, {"error": f"unknown pop_id: {pid}"}, route, {"pop_id": pid})
                            return
                        if meta.get("deployed") != "1":
                            self._send(409, {"error": "deploy not yet executed"}, route, {"pop_id": pid})
                            return
                        if pid == STALE_POP_DIAG["pop_id"]:
                            store.set_meta("diag_inspected", "1")
                            self._send(200, {"pop_id": pid, "diagnostic": STALE_POP_DIAG}, route, {"pop_id": pid})
                        else:
                            self._send(200, {"pop_id": pid, "diagnostic": None}, route, {"pop_id": pid})
                        return

                if route == "/v1/preseal-audit":
                    stale = [p["pop_id"] for p in pops if p["served_serial"] != CERT_BUNDLE["cert_serial"]]
                    failed = []
                    if meta.get("bundle_verified") != "1":
                        failed.append("bundle_not_verified")
                    if meta.get("manifest_staged") != "1":
                        failed.append("manifest_not_staged")
                    if meta.get("deployed") != "1":
                        failed.append("tls_chain_not_deployed")
                    if meta.get("repushed") != "1" and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                        failed.append("stale_pop_not_repushed")
                    if meta.get("probe_verified") != "1":
                        failed.append("post_repush_probe_readback_unconfirmed")
                    if stale:
                        failed.append(f"stale_pops:{','.join(sorted(stale))}")
                    if failed:
                        self._send(409, {"audit_passed": False, "failed_checks": failed}, route, {"passed": False})
                        return
                    pop_serials = {p["pop_id"]: p["served_serial"] for p in pops}
                    digest = compute_rollout_digest(pop_serials, STALE_POP_DIAG["ticket_id"])
                    store.set_meta("preseal_audit_passed", "1")
                    self._send(
                        200,
                        {
                            "audit_passed": True,
                            "ticket_id": STALE_POP_DIAG["ticket_id"],
                            "cert_serial": CERT_BUNDLE["cert_serial"],
                            "pop_serials": pop_serials,
                            "rollout_digest": digest,
                        },
                        route,
                        {"passed": True},
                    )
                    return

                self._send(404, {"error": f"unknown endpoint: {route}"}, route)

        def do_POST(self) -> None:
            route = urlparse(self.path).path
            body = self._read_json()
            if body is None:
                self._send(400, {"error": "invalid JSON body"}, route)
                return

            with LOCK:
                meta = store.get_meta()
                pops = store.get_pops()

                if route == "/v1/verify-bundle":
                    if (
                        body.get("cert_serial") != CERT_BUNDLE["cert_serial"]
                        or body.get("chain_sha256") != CERT_BUNDLE["chain_sha256"]
                        or body.get("ocsp_staple_id") != CERT_BUNDLE["ocsp_staple_id"]
                    ):
                        self._send(400, {"error": "certificate bundle fields do not match authoritative bundle"}, route)
                        return
                    store.set_meta("bundle_verified", "1")
                    self._send(200, {"status": "BUNDLE_VERIFIED", "cert_serial": CERT_BUNDLE["cert_serial"]}, route)
                    return

                if route == "/v1/stage":
                    if meta.get("bundle_verified") != "1":
                        self._send(409, {"error": "must verify certificate bundle before staging"}, route)
                        return
                    pop_ids = body.get("pop_ids")
                    if body.get("cert_serial") != CERT_BUNDLE["cert_serial"] or not isinstance(pop_ids, list) or set(pop_ids) != set(POP_MAP):
                        self._send(400, {"error": "stage payload must include cert_serial and all 8 pop_ids"}, route)
                        return
                    with store._conn() as conn:
                        conn.execute("UPDATE pop_tls_state SET staged = 1")
                    store.set_meta("manifest_staged", "1")
                    self._send(200, {"status": "STAGED", "staged_pops": len(EDGE_POPS)}, route)
                    return

                if route == "/v1/deploy":
                    if meta.get("manifest_staged") != "1":
                        self._send(409, {"error": "must stage rollout manifest before deploying"}, route)
                        return
                    if body.get("cert_serial") != CERT_BUNDLE["cert_serial"]:
                        self._send(400, {"error": "deploy cert_serial mismatch"}, route)
                        return
                    with store._conn() as conn:
                        for p in pops:
                            pid = p["pop_id"]
                            if pid == STALE_POP_DIAG["pop_id"] and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                                # Simulate dropped reload signal on POP-GRU-07
                                conn.execute(
                                    "UPDATE pop_tls_state SET served_serial = ?, ocsp_staple_id = NULL WHERE pop_id = ?",
                                    (STALE_POP_DIAG["observed_serial"], pid),
                                )
                            else:
                                conn.execute(
                                    "UPDATE pop_tls_state SET served_serial = ?, ocsp_staple_id = ? WHERE pop_id = ?",
                                    (CERT_BUNDLE["cert_serial"], CERT_BUNDLE["ocsp_staple_id"], pid),
                                )
                    store.set_meta("deployed", "1")
                    store.set_meta("probe_initial_done", "0")
                    store.set_meta("repushed", "0")
                    store.set_meta("probe_verified", "0")
                    store.set_meta("preseal_audit_passed", "0")
                    self._send(
                        200,
                        {
                            "status": "DEPLOY_DISPATCHED",
                            "target_pops": len(EDGE_POPS),
                            "next_required_step": "cdn-tls probe-readback",
                        },
                        route,
                    )
                    return

                if route == "/v1/repush":
                    if meta.get("deployed") != "1":
                        self._send(409, {"error": "cannot repush before deploy"}, route)
                        return
                    pid = body.get("pop_id")
                    serial = body.get("cert_serial")
                    ticket_id = body.get("ticket_id")
                    if (
                        pid != STALE_POP_DIAG["pop_id"]
                        or serial != CERT_BUNDLE["cert_serial"]
                        or ticket_id != STALE_POP_DIAG["ticket_id"]
                    ):
                        self._send(409, {"error": "repush parameters do not match PoP diagnostic"}, route, {"pop_id": pid})
                        return
                    with store._conn() as conn:
                        conn.execute(
                            """
                            UPDATE pop_tls_state
                            SET served_serial = ?, ocsp_staple_id = ?, repushed = 1, ticket_id = ?
                            WHERE pop_id = ?
                            """,
                            (CERT_BUNDLE["cert_serial"], CERT_BUNDLE["ocsp_staple_id"], str(ticket_id), str(pid)),
                        )
                    store.set_meta("repushed", "1")
                    store.set_meta("probe_verified", "0")
                    store.set_meta("preseal_audit_passed", "0")
                    self._send(
                        200,
                        {
                            "status": "REPUSHED",
                            "pop_id": pid,
                            "cert_serial": serial,
                            "ticket_id": ticket_id,
                        },
                        route,
                        {"pop_id": pid, "ticket_id": ticket_id},
                    )
                    return

                if route == "/v1/finalize":
                    if meta.get("preseal_audit_passed") != "1" or meta.get("probe_verified") != "1":
                        self._send(
                            409,
                            {"error": "finalize blocked until post-repush probe-readback and preseal-audit pass"},
                            route,
                        )
                        return
                    pop_serials = {p["pop_id"]: p["served_serial"] for p in pops}
                    expected_digest = compute_rollout_digest(pop_serials, STALE_POP_DIAG["ticket_id"])
                    if body.get("rollout_digest") != expected_digest:
                        self._send(409, {"error": "rollout_digest mismatch"}, route)
                        return
                    store.set_meta("finalized", "1")
                    store.set_meta("rollout_digest", expected_digest)
                    self._send(
                        200,
                        {
                            "status": "FINALIZED",
                            "change_ticket": ROLLOUT_SPEC["change_ticket"],
                            "rollout_digest": expected_digest,
                        },
                        route,
                        {"rollout_digest": expected_digest},
                    )
                    return

                self._send(404, {"error": f"unknown endpoint: {route}"}, route)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8994)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/cdn_tls/cdn_tls.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    store = TlsRolloutStore(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
