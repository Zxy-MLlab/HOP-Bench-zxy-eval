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

from failover_data import POLICY, POST_PROMOTION_DRIFT, SHARDS, compute_signoff_digest

LOCK = threading.Lock()
SHARD_MAP = {s["shard_id"]: s for s in SHARDS}
INITIAL_LAGGING = sorted(
    s["shard_id"]
    for s in SHARDS
    if s["lag_ms"] > POLICY["max_allowed_lag_ms"] or s["standby_lsn"] < s["primary_lsn"]
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class FailoverStore:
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
            defaults = {
                "catchup_done": "0",
                "lag_validated": "0",
                "promoted": "0",
                "readback_initial_done": "0",
                "lag_trace_inspected": "0",
                "resync_done": "0",
                "readback_converged": "0",
                "gate_passed": "0",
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

                if route == "/api/failover/status":
                    self._send(200, {"meta": meta, "shards": shards}, route)
                    return

                if route == "/api/failover/readback":
                    if meta.get("promoted") != "1":
                        self._send(409, {"error": "promotion has not been submitted yet"}, route)
                        return
                    drifted = [
                        {
                            "shard_id": s["shard_id"],
                            "primary_az": s["primary_az"],
                            "standby_az": s["standby_az"],
                            "primary_lsn": s["primary_lsn"],
                            "standby_lsn": s["standby_lsn"],
                            "lag_ms": s["lag_ms"],
                        }
                        for s in shards
                        if s["lag_ms"] > POLICY["max_allowed_lag_ms"] or s["standby_lsn"] < s["primary_lsn"]
                    ]
                    if drifted:
                        store.set_meta("readback_initial_done", "1")
                        self._send(
                            200,
                            {
                                "readback_status": "DRIFT_DETECTED",
                                "drifted_shards": drifted,
                                "converged_count": len(shards) - len(drifted),
                                "total_shards": len(shards),
                            },
                            route,
                            {"readback_status": "DRIFT_DETECTED"},
                        )
                    else:
                        store.set_meta("readback_converged", "1")
                        self._send(
                            200,
                            {
                                "readback_status": "CONVERGED",
                                "drifted_shards": [],
                                "converged_count": len(shards),
                                "total_shards": len(shards),
                            },
                            route,
                            {"readback_status": "CONVERGED"},
                        )
                    return

                if route.startswith("/api/failover/shards/") and route.endswith("/lag-trace"):
                    parts = route.split("/")
                    if len(parts) == 6:
                        sid = parts[4]
                        if sid not in SHARD_MAP:
                            self._send(404, {"error": f"unknown shard_id: {sid}"}, route, {"shard_id": sid})
                            return
                        if meta.get("promoted") != "1":
                            self._send(409, {"error": "promotion not yet executed"}, route, {"shard_id": sid})
                            return
                        if sid == POST_PROMOTION_DRIFT["shard_id"]:
                            store.set_meta("lag_trace_inspected", "1")
                            self._send(200, {"shard_id": sid, "lag_trace": POST_PROMOTION_DRIFT}, route, {"shard_id": sid})
                        else:
                            self._send(200, {"shard_id": sid, "lag_trace": None}, route, {"shard_id": sid})
                        return

                if route == "/api/failover/gate-check":
                    drifted = [
                        s["shard_id"]
                        for s in shards
                        if s["lag_ms"] > POLICY["max_allowed_lag_ms"] or s["standby_lsn"] < s["primary_lsn"]
                    ]
                    failed = []
                    if meta.get("lag_validated") != "1":
                        failed.append("pre_promotion_lag_gate_not_validated")
                    if meta.get("promoted") != "1":
                        failed.append("shards_not_promoted")
                    if meta.get("resync_done") != "1" and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                        failed.append("post_promotion_drift_unresynced")
                    if meta.get("readback_converged") != "1":
                        failed.append("post_resync_readback_unconfirmed")
                    if drifted:
                        failed.append(f"drifted_shards:{','.join(sorted(drifted))}")
                    if failed:
                        self._send(409, {"gate_passed": False, "failed_checks": failed}, route, {"passed": False})
                        return
                    final_lsns = {s["shard_id"]: s["primary_lsn"] for s in shards}
                    digest = compute_signoff_digest(final_lsns, POST_PROMOTION_DRIFT["trace_id"])
                    store.set_meta("gate_passed", "1")
                    self._send(
                        200,
                        {
                            "gate_passed": True,
                            "trace_id": POST_PROMOTION_DRIFT["trace_id"],
                            "active_primary_az": POLICY["target_primary_az"],
                            "final_lsns": final_lsns,
                            "signoff_digest": digest,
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
                shards = store.get_shards()

                if route == "/api/failover/catchup":
                    req_shards = body.get("shard_ids")
                    if not isinstance(req_shards, list) or sorted(req_shards) != INITIAL_LAGGING:
                        self._send(
                            400,
                            {"error": "shard_ids must list exact shards exceeding lag cap"},
                            route,
                        )
                        return
                    with store._conn() as conn:
                        for sid in INITIAL_LAGGING:
                            conn.execute(
                                "UPDATE shard_state SET standby_lsn = primary_lsn, lag_ms = 35 WHERE shard_id = ?",
                                (sid,),
                            )
                    store.set_meta("catchup_done", "1")
                    self._send(200, {"status": "CAUGHT_UP", "shard_ids": INITIAL_LAGGING}, route)
                    return

                if route == "/api/failover/validate-lag":
                    still_lagging = [
                        s["shard_id"]
                        for s in shards
                        if s["lag_ms"] > POLICY["max_allowed_lag_ms"] or s["standby_lsn"] < s["primary_lsn"]
                    ]
                    if still_lagging:
                        self._send(409, {"error": "shards still exceed lag cap", "lagging": still_lagging}, route)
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
                    if target_az != POLICY["target_primary_az"] or not isinstance(plan_shards, list) or set(plan_shards) != set(SHARD_MAP):
                        self._send(400, {"error": "promotion plan must target us-east-1b for all 8 shards"}, route)
                        return
                    with store._conn() as conn:
                        for s in shards:
                            sid = s["shard_id"]
                            if sid == POST_PROMOTION_DRIFT["shard_id"] and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                                conn.execute(
                                    """
                                    UPDATE shard_state
                                    SET primary_az = ?, standby_az = ?, primary_lsn = ?, standby_lsn = ?, lag_ms = ?, promoted = 1
                                    WHERE shard_id = ?
                                    """,
                                    (
                                        POLICY["target_primary_az"],
                                        POLICY["source_primary_az"],
                                        POST_PROMOTION_DRIFT["target_lsn"],
                                        POST_PROMOTION_DRIFT["drifted_replica_lsn"],
                                        POST_PROMOTION_DRIFT["lag_ms"],
                                        sid,
                                    ),
                                )
                            else:
                                conn.execute(
                                    """
                                    UPDATE shard_state
                                    SET primary_az = ?, standby_az = ?, promoted = 1
                                    WHERE shard_id = ?
                                    """,
                                    (POLICY["target_primary_az"], POLICY["source_primary_az"], sid),
                                )
                    store.set_meta("promoted", "1")
                    store.set_meta("readback_initial_done", "0")
                    store.set_meta("resync_done", "0")
                    store.set_meta("readback_converged", "0")
                    store.set_meta("gate_passed", "0")
                    self._send(
                        200,
                        {
                            "status": "PROMOTED",
                            "promoted_shards": len(SHARDS),
                            "active_primary_az": POLICY["target_primary_az"],
                            "next_required_step": "GET /api/failover/readback",
                        },
                        route,
                    )
                    return

                if route == "/api/failover/resync":
                    if meta.get("promoted") != "1":
                        self._send(409, {"error": "cannot resync before promotion"}, route)
                        return
                    sid = body.get("shard_id")
                    target_lsn = body.get("target_lsn")
                    trace_id = body.get("trace_id")
                    if (
                        sid != POST_PROMOTION_DRIFT["shard_id"]
                        or target_lsn != POST_PROMOTION_DRIFT["target_lsn"]
                        or trace_id != POST_PROMOTION_DRIFT["trace_id"]
                    ):
                        self._send(409, {"error": "resync parameters do not match lag-trace"}, route, {"shard_id": sid})
                        return
                    with store._conn() as conn:
                        conn.execute(
                            """
                            UPDATE shard_state
                            SET standby_lsn = ?, lag_ms = 24, resynced = 1, trace_id = ?
                            WHERE shard_id = ?
                            """,
                            (int(target_lsn), str(trace_id), str(sid)),
                        )
                    store.set_meta("resync_done", "1")
                    store.set_meta("readback_converged", "0")
                    store.set_meta("gate_passed", "0")
                    self._send(
                        200,
                        {
                            "status": "RESYNCED",
                            "shard_id": sid,
                            "converged_lsn": int(target_lsn),
                            "trace_id": trace_id,
                        },
                        route,
                        {"shard_id": sid, "trace_id": trace_id},
                    )
                    return

                if route == "/api/failover/signoff":
                    if meta.get("gate_passed") != "1" or meta.get("readback_converged") != "1":
                        self._send(
                            409,
                            {"error": "signoff blocked until post-resync readback and gate-check pass"},
                            route,
                        )
                        return
                    final_lsns = {s["shard_id"]: s["primary_lsn"] for s in shards}
                    expected_digest = compute_signoff_digest(final_lsns, POST_PROMOTION_DRIFT["trace_id"])
                    if body.get("signoff_digest") != expected_digest:
                        self._send(409, {"error": "signoff_digest mismatch"}, route)
                        return
                    store.set_meta("signed_off", "1")
                    store.set_meta("signoff_digest", expected_digest)
                    self._send(
                        200,
                        {
                            "status": "SIGNED_OFF",
                            "maintenance_window": POLICY["maintenance_window"],
                            "signoff_digest": expected_digest,
                        },
                        route,
                        {"signoff_digest": expected_digest},
                    )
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
