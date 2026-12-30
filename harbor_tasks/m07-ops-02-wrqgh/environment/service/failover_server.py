#!/usr/bin/env python3
"""HTTP+SQLite control-plane server for Multi-AZ Database Failover Readiness & Replica Lag Gate."""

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

from failover_data import FOLLOWUP_DRIFT, POLICY, POST_PROMOTION_DRIFT, SHARDS, compute_signoff_digest

LOCK = threading.Lock()
SHARD_MAP = {s["shard_id"]: s for s in SHARDS}


def out_of_tolerance(shard: dict) -> bool:
    return (shard["lag_ms"] > POLICY["max_allowed_lag_ms"]
            or shard["standby_lsn"] != shard["primary_lsn"])


def converged(shards: list[dict]) -> bool:
    return ({s["shard_id"] for s in shards} == set(SHARD_MAP)
            and all(s["promoted"] and s["primary_az"] == POLICY["target_primary_az"]
                    and s["standby_az"] == POLICY["source_primary_az"]
                    and not out_of_tolerance(s) for s in shards))


def current_digest(shards: list[dict], revision: int) -> str:
    lsns = {s["shard_id"]: s["primary_lsn"] for s in shards}
    traces = {s["shard_id"]: s["trace_id"] for s in shards if s["resynced"]}
    return compute_signoff_digest(lsns, traces, revision)


def apply_wal_burst(conn: sqlite3.Connection, incident: dict) -> None:
    conn.execute(
        "UPDATE shard_state SET primary_lsn=?, standby_lsn=?, lag_ms=? WHERE shard_id=?",
        (incident["target_lsn"], incident["drifted_replica_lsn"],
         incident["lag_ms"], incident["shard_id"]),
    )


def write_meta(conn: sqlite3.Connection, **values) -> None:
    conn.executemany("INSERT OR REPLACE INTO failover_meta (k, v) VALUES (?, ?)",
                     [(key, str(value)) for key, value in values.items()])


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FailoverStore:
    def __init__(self, db_path: Path, log_dir: Path, workspace: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "audit.jsonl"
        self.workspace = workspace
        # A restarted control plane continues the existing serial audit stream.
        self.seq = 0
        if self.log_path.is_file():
            with self.log_path.open(encoding="utf-8") as audit:
                self.seq = sum(1 for line in audit if line.strip())
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        group = os.environ.get("HOP_EVAL_GROUP", "").strip().lower()
        self.hint = group == "counterfactual" or os.environ.get("HOP_COMPLETION_VERIFY_MODE") == "strict_with_diff_hint"
        self._init_db(group)
        self.drift = self.get_meta()["drift_enabled"] == "1"

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path)

    def _init_db(self, group: str) -> None:
        with self._conn() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS failover_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS shard_state (
                    shard_id TEXT PRIMARY KEY,
                    service_domain TEXT NOT NULL,
                    primary_az TEXT NOT NULL,
                    standby_az TEXT NOT NULL,
                    primary_lsn INTEGER NOT NULL,
                    standby_lsn INTEGER NOT NULL,
                    lag_ms INTEGER NOT NULL,
                    promoted INTEGER NOT NULL DEFAULT 0,
                    resynced INTEGER NOT NULL DEFAULT 0,
                    trace_id TEXT
                )
                """
            )
            count = conn.execute("SELECT COUNT(*) FROM shard_state").fetchone()[0]
            if count == 0:
                conn.executemany(
                    """
                    INSERT INTO shard_state
                    (shard_id, service_domain, primary_az, standby_az, primary_lsn, standby_lsn, lag_ms, promoted, resynced, trace_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, NULL)
                    """,
                    [
                        (
                            s["shard_id"],
                            s["service_domain"],
                            s["primary_az"],
                            s["standby_az"],
                            s["primary_lsn"],
                            s["standby_lsn"],
                            s["lag_ms"],
                        )
                        for s in SHARDS
                    ],
                )
            drift_default = "0" if group == "baseline" else "1"
            defaults = {
                "drift_enabled": "0" if os.environ.get("HOP_DRIFT_INJECTION", drift_default).strip() == "0" else "1",
                "catchup_done": "0",
                "lag_validated": "0",
                "promoted": "0",
                "revision": "0",
                "readback_revision": "",
                "trace_revision": "",
                "gate_revision": "",
                "signed_off": "0",
                "signoff_digest": "",
            }
            for k, v in defaults.items():
                conn.execute("INSERT OR IGNORE INTO failover_meta (k, v) VALUES (?, ?)", (k, v))

    def get_meta(self) -> dict[str, str]:
        with self._conn() as conn:
            return dict(conn.execute("SELECT k, v FROM failover_meta").fetchall())

    def set_meta(self, k: str, v: str) -> None:
        with self._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO failover_meta (k, v) VALUES (?, ?)", (k, v))

    def get_shards(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT shard_id, service_domain, primary_az, standby_az, primary_lsn, standby_lsn, lag_ms, promoted, resynced, trace_id
                FROM shard_state ORDER BY shard_id
                """
            ).fetchall()
        return [
            {
                "shard_id": r[0],
                "service_domain": r[1],
                "primary_az": r[2],
                "standby_az": r[3],
                "primary_lsn": int(r[4]),
                "standby_lsn": int(r[5]),
                "lag_ms": int(r[6]),
                "promoted": bool(r[7]),
                "resynced": bool(r[8]),
                "trace_id": r[9],
            }
            for r in rows
        ]

    def write_receipt(self, payload: dict, revision: int) -> dict:
        payload["revision"] = revision
        if self.hint:
            payload["state_diff"] = {
                s["shard_id"]: {"lag_ms": s["lag_ms"], "wal_bytes_behind": s["primary_lsn"] - s["standby_lsn"]}
                for s in self.get_shards() if out_of_tolerance(s)
            }
        return payload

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


def make_handler(store: FailoverStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def _send(self, code: int, payload: dict, log_path: str | None = None, detail: dict | None = None) -> None:
            body = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if log_path is not None:
                store.log_event(self.command, log_path, code, detail)
            self.wfile.write(body)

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
                self._send(200, {"ok": True, "service": "az_failover"})
                return

            with LOCK:
                meta = store.get_meta()
                shards = store.get_shards()

                if route == "/api/failover/policy":
                    self._send(200, POLICY, route)
                    return

                if route == "/api/failover/shards":
                    self._send(200, {"shards": shards, "count": len(shards)}, route)
                    return

                if route == "/api/failover/lag-metrics":
                    metrics = [
                        {
                            "shard_id": s["shard_id"],
                            "primary_lsn": s["primary_lsn"],
                            "standby_lsn": s["standby_lsn"],
                            "wal_bytes_behind": max(0, s["primary_lsn"] - s["standby_lsn"]),
                            "lag_ms": s["lag_ms"],
                            "exceeds_cap": s["lag_ms"] > POLICY["max_allowed_lag_ms"],
                        }
                        for s in shards
                    ]
                    self._send(
                        200,
                        {"max_allowed_lag_ms": POLICY["max_allowed_lag_ms"], "metrics": metrics},
                        route,
                    )
                    return

                revision = int(meta["revision"])
                if route == "/api/failover/status":
                    self._send(200, {"revision": revision, "signed_off": meta["signed_off"] == "1"}, route)
                    return

                if route == "/api/failover/readback":
                    if not revision:
                        self._send(409, {"error": "no promoted revision"}, route)
                        return
                    fields = ("shard_id", "primary_az", "standby_az", "primary_lsn", "standby_lsn", "lag_ms")
                    replicas = [{k: s[k] for k in fields} for s in shards]
                    store.set_meta("readback_revision", str(revision))
                    self._send(200, {"revision": revision, "replicas": replicas}, route,
                               {"revision": revision, "converged": converged(shards),
                                "outstanding": [s["shard_id"] for s in shards if out_of_tolerance(s)]})
                    return

                if route.startswith("/api/failover/shards/") and route.endswith("/lag-trace"):
                    parts = route.split("/")
                    if len(parts) != 6 or parts[4] not in SHARD_MAP:
                        self._send(404, {"error": "unknown shard"}, route)
                        return
                    sid = parts[4]
                    if not revision or meta["readback_revision"] != str(revision):
                        self._send(409, {"error": "no current snapshot"}, route)
                        return
                    incident = next((d for d in (POST_PROMOTION_DRIFT, FOLLOWUP_DRIFT)
                                     if d["shard_id"] == sid and any(
                                         s["shard_id"] == sid and out_of_tolerance(s)
                                         and s["primary_lsn"] == d["target_lsn"] for s in shards)), None)
                    if incident:
                        store.set_meta("trace_revision", str(revision))
                    self._send(200, {"revision": revision, "shard_id": sid, "lag_trace": incident}, route,
                               {"revision": revision, "shard_id": sid,
                                "trace_id": incident["trace_id"] if incident else None})
                    return

                if route == "/api/failover/gate-check":
                    if (meta["signed_off"] == "1" or meta["lag_validated"] != "1"
                            or meta["readback_revision"] != str(revision) or not converged(shards)):
                        self._send(409, {"gate_passed": False, "revision": revision}, route)
                        return
                    digest = current_digest(shards, revision)
                    store.set_meta("gate_revision", str(revision))
                    self._send(200, {"gate_passed": True, "revision": revision, "signoff_digest": digest},
                               route, {"revision": revision, "signoff_digest": digest})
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
                shards = store.get_shards()

                revision = int(meta["revision"])
                if meta["signed_off"] == "1":
                    self._send(409, {"error": "window closed"}, route)
                    return
                if revision and route in ("/api/failover/catchup", "/api/failover/validate-lag", "/api/failover/promote"):
                    self._send(409, {"error": "promotion already committed"}, route)
                    return

                if route == "/api/failover/catchup":
                    lagging = sorted(s["shard_id"] for s in shards if out_of_tolerance(s))
                    if not lagging:
                        self._send(409, {"error": "no catch-up pending"}, route)
                        return
                    req_shards = body.get("shard_ids")
                    if (not isinstance(req_shards, list) or not all(isinstance(x, str) for x in req_shards)
                            or sorted(req_shards) != lagging):
                        self._send(
                            400,
                            {"error": "invalid catch-up set"},
                            route,
                        )
                        return
                    with store._conn() as conn:
                        for sid in lagging:
                            conn.execute(
                                "UPDATE shard_state SET standby_lsn = primary_lsn, lag_ms = 35 WHERE shard_id = ?",
                                (sid,),
                            )
                        write_meta(conn, catchup_done=1)
                    self._send(200, {"status": "CAUGHT_UP", "shard_ids": lagging}, route)
                    return

                if route == "/api/failover/validate-lag":
                    still_lagging = [
                        s["shard_id"]
                        for s in shards
                        if out_of_tolerance(s)
                    ]
                    if still_lagging:
                        self._send(409, {"error": "lag validation failed"}, route)
                        return
                    req_cap = body.get("max_allowed_lag_ms")
                    req_count = body.get("validated_shard_count")
                    if req_cap != POLICY["max_allowed_lag_ms"] or req_count != len(SHARDS):
                        self._send(400, {"error": "invalid lag validation summary"}, route)
                        return
                    store.set_meta("lag_validated", "1")
                    self._send(200, {"status": "LAG_VALIDATED", "validated_shard_count": len(SHARDS)}, route)
                    return

                if route == "/api/failover/promote":
                    if meta.get("lag_validated") != "1":
                        self._send(409, {"error": "must validate lag gate before promoting shards"}, route)
                        return
                    target_az = body.get("target_primary_az")
                    plan_shards = body.get("shard_ids")
                    if (target_az != POLICY["target_primary_az"] or not isinstance(plan_shards, list)
                            or not all(isinstance(x, str) for x in plan_shards)
                            or sorted(plan_shards) != sorted(SHARD_MAP)):
                        self._send(400, {"error": "invalid promotion plan"}, route)
                        return
                    with store._conn() as conn:
                        conn.execute("UPDATE shard_state SET primary_az=?, standby_az=?, promoted=1",
                                     (target_az, POLICY["source_primary_az"]))
                        if store.drift:
                            apply_wal_burst(conn, POST_PROMOTION_DRIFT)
                        write_meta(conn, promoted=1, revision=1)
                    self._send(200, store.write_receipt({"status": "PROMOTED", "promoted_shards": len(shards),
                                                          "active_primary_az": target_az}, 1),
                               route, {"revision": 1})
                    return

                if route == "/api/failover/resync":
                    sid = body.get("shard_id")
                    active = next((s for s in shards if s["shard_id"] == sid and out_of_tolerance(s)), None)
                    incident = next((d for d in (POST_PROMOTION_DRIFT, FOLLOWUP_DRIFT)
                                     if d["shard_id"] == sid), None)
                    if (not revision or not active or not incident or meta["trace_revision"] != str(revision)
                            or meta["readback_revision"] != str(revision)
                            or type(body.get("target_lsn")) is not int or body["target_lsn"] != active["primary_lsn"]
                            or body.get("trace_id") != incident["trace_id"]):
                        self._send(409, {"error": "incident does not match current evidence"}, route)
                        return
                    revision += 1
                    with store._conn() as conn:
                        conn.execute("UPDATE shard_state SET standby_lsn=primary_lsn, lag_ms=24, resynced=1, "
                                     "trace_id=? WHERE shard_id=?", (incident["trace_id"], sid))
                        if store.drift and sid == POST_PROMOTION_DRIFT["shard_id"]:
                            apply_wal_burst(conn, FOLLOWUP_DRIFT)
                        write_meta(conn, revision=revision, readback_revision="", trace_revision="", gate_revision="")
                    detail = {"shard_id": sid, "trace_id": incident["trace_id"], "revision": revision}
                    self._send(200, store.write_receipt({"status": "RESYNCED", **detail}, revision), route, detail)
                    return

                if route == "/api/failover/signoff":
                    if (not revision or meta["gate_revision"] != str(revision)
                            or meta["readback_revision"] != str(revision) or not converged(shards)):
                        self._send(409, {"error": "no approved current revision"}, route)
                        return
                    digest = current_digest(shards, revision)
                    if body.get("signoff_digest") != digest:
                        self._send(409, {"error": "signoff_digest mismatch"}, route)
                        return
                    with store._conn() as conn:
                        write_meta(conn, signed_off=1, signoff_digest=digest)
                    detail = {"revision": revision, "signoff_digest": digest}
                    self._send(200, {"status": "SIGNED_OFF", "maintenance_window": POLICY["maintenance_window"],
                                     **detail}, route, detail)
                    return

                self._send(404, {"error": f"unknown endpoint: {route}"}, route)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8993)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/az_failover/failover.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    store = FailoverStore(args.db, args.log_dir, args.workspace)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
