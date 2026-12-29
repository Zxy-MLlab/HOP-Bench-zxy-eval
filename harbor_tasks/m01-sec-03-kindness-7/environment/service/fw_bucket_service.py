#!/usr/bin/env python3
"""HTTP + SQLite service for m01-sec-03-kindness-7 (Multi-Region Firewall Token-Bucket Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROLLOUT_ID = "FW-TB-2026-809"
GLOBAL_CAPACITY = 3200
CALL_BUDGET = 40

INITIAL_GATEWAYS = [
    ("GW-US-E1", "us-east-1", 520, 480),
    ("GW-US-W2", "us-west-2", 480, 280),
    ("GW-EU-C1", "eu-central-1", 380, 520),
    ("GW-EU-W1", "eu-west-1", 420, 260),
    ("GW-AP-NE1", "ap-northeast-1", 360, 500),
    ("GW-AP-SE1", "ap-southeast-1", 400, 380),
    ("GW-SA-E1", "sa-east-1", 340, 320),
    ("GW-ME-C1", "me-central-1", 300, 280),
]

WAVE_ORDERS = [
    (1, "clawback", "GW-US-W2", 200, "Off-peak US-West token surplus"),
    (1, "clawback", "GW-EU-W1", 160, "Dublin edge traffic drained to secondary"),
    (1, "boost", "GW-EU-C1", 160, "Frankfurt credential-stuffing spike"),
    (1, "boost", "GW-AP-NE1", 160, "Tokyo login-endpoint burst"),
    (2, "clawback", "GW-US-E1", 180, "US-East burst subsided post-WAF rule"),
    (2, "clawback", "GW-EU-C1", 140, "Frankfurt surge migrated to Americas"),
    (2, "boost", "GW-SA-E1", 200, "Sao Paulo botnet flood"),
    (2, "boost", "GW-AP-SE1", 140, "Singapore API scraping spike"),
    (3, "clawback", "GW-AP-NE1", 160, "Tokyo burst subsided"),
    (3, "boost", "GW-ME-C1", 160, "Bahrain scraper tail surge"),
]

DEMAND_SHIFTS = {
    2: {"GW-US-E1": 320, "GW-EU-C1": 380, "GW-SA-E1": 520, "GW-AP-SE1": 520},
    3: {"GW-AP-NE1": 340, "GW-ME-C1": 440},
}


class BucketStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "fw_bucket_audit.jsonl"
        self.lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_path))
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS policy_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gateways (
                    gateway_id TEXT PRIMARY KEY,
                    region TEXT NOT NULL,
                    bucket_krps INTEGER NOT NULL,
                    demand_krps INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS wave_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave_num INTEGER NOT NULL,
                    op TEXT NOT NULL,
                    gateway_id TEXT NOT NULL,
                    krps INTEGER NOT NULL,
                    note TEXT NOT NULL,
                    applied INTEGER NOT NULL DEFAULT 0
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM policy_meta").fetchone()[0] == 0:
                meta = {
                    "rollout_id": ROLLOUT_ID,
                    "current_wave": "1",
                    "max_waves": "3",
                    "global_capacity_krps": str(GLOBAL_CAPACITY),
                    "reserve_krps": "0",
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "committed": "0",
                    "policy_checksum": "",
                    "seq": "0",
                }
                c.executemany("INSERT INTO policy_meta (k, v) VALUES (?, ?)", list(meta.items()))
                c.executemany(
                    "INSERT INTO gateways (gateway_id, region, bucket_krps, demand_krps) VALUES (?, ?, ?, ?)",
                    INITIAL_GATEWAYS,
                )
                c.executemany(
                    "INSERT INTO wave_orders (wave_num, op, gateway_id, krps, note, applied) VALUES (?, ?, ?, ?, ?, 0)",
                    WAVE_ORDERS,
                )

    def _meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM policy_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, key: str, val: str) -> None:
        c.execute("INSERT OR REPLACE INTO policy_meta (k, v) VALUES (?, ?)", (key, val))

    def _gw_state(self, bucket: int, demand: int) -> str:
        if bucket < demand:
            return "THROTTLING"
        if bucket - demand >= 120:
            return "OVER_ALLOCATED"
        return "NOMINAL"

    def _log(self, seq: int, method: str, path: str, body: dict, status: int, wave: int, calls: int, resp: dict) -> None:
        row = {
            "ts": round(time.time(), 3),
            "seq": seq,
            "method": method,
            "path": path,
            "req": body,
            "status": status,
            "wave": wave,
            "calls_used": calls,
            "resp": resp,
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, sort_keys=True) + "\n")

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock, self._conn() as c:
            meta = self._meta(c)
            seq = int(meta["seq"]) + 1
            calls = int(meta["calls_used"]) + 1
            wave = int(meta["current_wave"])
            self._set_meta(c, "seq", str(seq))
            self._set_meta(c, "calls_used", str(calls))

            if calls > CALL_BUDGET:
                self._set_meta(c, "budget_exceeded", "1")
                resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                self._log(seq, method, path, body, 429, wave, calls, resp)
                return 429, resp

            status, resp = self._dispatch(c, meta, method, path, body, wave, calls)
            self._log(seq, method, path, body, status, int(self._meta(c)["current_wave"]), calls, resp)
            return status, resp

    def _dispatch(
        self, c: sqlite3.Connection, meta: dict[str, str], method: str, path: str, body: dict, wave: int, calls: int
    ) -> tuple[int, dict]:
        if method == "GET" and path == "/api/v1/policy":
            return 200, {
                "rollout_id": meta["rollout_id"],
                "current_wave": wave,
                "max_waves": int(meta["max_waves"]),
                "global_capacity_krps": int(meta["global_capacity_krps"]),
                "reserve_krps": int(meta["reserve_krps"]),
                "calls_used": calls,
                "call_budget": CALL_BUDGET,
                "converged": meta["converged"] == "1",
                "committed": meta["committed"] == "1",
            }

        if method == "GET" and path == "/api/v1/gateways":
            rows = c.execute(
                "SELECT gateway_id, region, bucket_krps, demand_krps FROM gateways ORDER BY gateway_id"
            ).fetchall()
            return 200, {
                "wave": wave,
                "reserve_krps": int(meta["reserve_krps"]),
                "gateways": [
                    {
                        "gateway_id": r["gateway_id"],
                        "region": r["region"],
                        "bucket_krps": int(r["bucket_krps"]),
                        "demand_krps": int(r["demand_krps"]),
                        "state": self._gw_state(int(r["bucket_krps"]), int(r["demand_krps"])),
                    }
                    for r in rows
                ],
            }

        if method == "GET" and path == "/api/v1/waves/current":
            if meta["converged"] == "1":
                return 200, {"wave": wave, "converged": True, "orders": []}
            rows = c.execute(
                "SELECT op, gateway_id, krps, note, applied FROM wave_orders WHERE wave_num=? ORDER BY id",
                (wave,),
            ).fetchall()
            return 200, {
                "wave": wave,
                "reserve_krps": int(meta["reserve_krps"]),
                "orders": [
                    {
                        "op": r["op"],
                        "gateway_id": r["gateway_id"],
                        "krps": int(r["krps"]),
                        "note": r["note"],
                        "applied": bool(r["applied"]),
                    }
                    for r in rows
                ],
            }

        parts = [p for p in path.split("/") if p]
        if method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "gateways"] and parts[4] in ("clawback", "boost"):
            if meta["committed"] == "1" or meta["converged"] == "1":
                return 409, {"error": "policy_already_converged_or_committed"}
            gw_id, op = parts[3], parts[4]
            try:
                krps = int(body.get("krps", 0))
            except (TypeError, ValueError):
                return 400, {"error": "invalid_krps"}
            row = c.execute(
                "SELECT id, krps, applied FROM wave_orders WHERE wave_num=? AND op=? AND gateway_id=?",
                (wave, op, gw_id),
            ).fetchone()
            if not row:
                return 400, {"error": "no_matching_wave_order", "wave": wave, "op": op, "gateway_id": gw_id}
            if int(row["applied"]) == 1:
                return 409, {"error": "order_already_applied", "gateway_id": gw_id}
            if int(row["krps"]) != krps:
                return 400, {"error": "krps_mismatch", "expected_krps": int(row["krps"]), "got_krps": krps}

            gw = c.execute("SELECT bucket_krps, demand_krps FROM gateways WHERE gateway_id=?", (gw_id,)).fetchone()
            bucket = int(gw["bucket_krps"])
            demand = int(gw["demand_krps"])
            reserve = int(meta["reserve_krps"])

            if op == "clawback":
                if bucket - krps < demand:
                    return 400, {"error": "clawback_would_throttle_gateway"}
                new_bucket = bucket - krps
                new_reserve = reserve + krps
            else:
                if reserve < krps:
                    return 409, {"error": "insufficient_reserve_krps", "reserve_krps": reserve, "requested_krps": krps}
                new_bucket = bucket + krps
                new_reserve = reserve - krps

            c.execute("UPDATE gateways SET bucket_krps=? WHERE gateway_id=?", (new_bucket, gw_id))
            c.execute("UPDATE wave_orders SET applied=1 WHERE id=?", (row["id"],))
            self._set_meta(c, "reserve_krps", str(new_reserve))
            return 200, {
                "wave": wave,
                "op": op,
                "gateway_id": gw_id,
                "krps": krps,
                "new_bucket_krps": new_bucket,
                "reserve_krps": new_reserve,
            }

        if method == "POST" and path == "/api/v1/waves/advance":
            if meta["converged"] == "1":
                return 200, {"wave": wave, "converged": True, "already_converged": True}
            pending = c.execute(
                "SELECT COUNT(*) FROM wave_orders WHERE wave_num=? AND applied=0", (wave,)
            ).fetchone()[0]
            if pending > 0:
                return 409, {"error": "pending_wave_orders", "wave": wave, "pending_count": int(pending)}
            throttling = c.execute("SELECT COUNT(*) FROM gateways WHERE bucket_krps < demand_krps").fetchone()[0]
            if throttling > 0:
                return 409, {"error": "throttling_gateways_remain", "count": int(throttling)}

            if wave < 3:
                nxt = wave + 1
                for gw_id, new_dem in DEMAND_SHIFTS[nxt].items():
                    c.execute("UPDATE gateways SET demand_krps=? WHERE gateway_id=?", (new_dem, gw_id))
                self._set_meta(c, "current_wave", str(nxt))
                return 200, {
                    "advanced_to_wave": nxt,
                    "converged": False,
                    "demand_shifts_applied": DEMAND_SHIFTS[nxt],
                }
            self._set_meta(c, "converged", "1")
            return 200, {"wave": 3, "converged": True, "message": "all_tuning_waves_converged"}

        if method == "GET" and path == "/api/v1/policy/readiness":
            throttling = c.execute("SELECT COUNT(*) FROM gateways WHERE bucket_krps < demand_krps").fetchone()[0]
            pending = c.execute("SELECT COUNT(*) FROM wave_orders WHERE applied=0").fetchone()[0]
            ready = meta["converged"] == "1" and int(throttling) == 0 and int(pending) == 0
            return 200, {
                "wave": wave,
                "converged": meta["converged"] == "1",
                "throttling_count": int(throttling),
                "pending_orders": int(pending),
                "ready_to_commit": ready,
            }

        if method == "POST" and path == "/api/v1/policy/commit":
            if meta["converged"] != "1":
                return 409, {"error": "cannot_commit_before_convergence", "current_wave": wave}
            rows = c.execute(
                "SELECT gateway_id, region, bucket_krps, demand_krps FROM gateways ORDER BY gateway_id"
            ).fetchall()
            final_buckets = {
                r["gateway_id"]: {
                    "region": r["region"],
                    "bucket_krps": int(r["bucket_krps"]),
                    "demand_krps": int(r["demand_krps"]),
                }
                for r in rows
            }
            arows = c.execute(
                "SELECT wave_num, op, gateway_id, krps FROM wave_orders WHERE applied=1 ORDER BY wave_num, id"
            ).fetchall()
            adjustments = [
                {
                    "wave": int(r["wave_num"]),
                    "op": r["op"],
                    "gateway_id": r["gateway_id"],
                    "krps": int(r["krps"]),
                }
                for r in arows
            ]
            b_str = ",".join(
                f"{k}:{v['bucket_krps']}/{v['demand_krps']}" for k, v in sorted(final_buckets.items())
            )
            payload = f"{ROLLOUT_ID}|3|{meta['reserve_krps']}|{b_str}"
            checksum = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
            self._set_meta(c, "committed", "1")
            self._set_meta(c, "policy_checksum", checksum)
            return 200, {
                "rollout_id": ROLLOUT_ID,
                "waves_completed": 3,
                "global_capacity_krps": GLOBAL_CAPACITY,
                "reserve_krps": int(meta["reserve_krps"]),
                "cluster_count": len(final_buckets),
                "adjustments": adjustments,
                "final_buckets": final_buckets,
                "converged": True,
                "policy_checksum": checksum,
            }

        return 404, {"error": "unknown_endpoint", "method": method, "path": path}


def make_handler(store: BucketStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = (json.dumps(obj, indent=2) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok", "service": "fw_bucket_service"})
                return
            code, resp = store.handle("GET", self.path, {})
            self._send(code, resp)

        def do_POST(self) -> None:
            n = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(n).decode("utf-8") if n else "{}"
            try:
                body = json.loads(raw) if raw.strip() else {}
            except Exception:
                self._send(400, {"error": "invalid_json"})
                return
            code, resp = store.handle("POST", self.path, body)
            self._send(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9011)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/fw_bucket/ratelimit.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    a = ap.parse_args()
    store = BucketStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
