#!/usr/bin/env python3
"""HTTP+SQLite Multi-Cluster Secret-Lease Revocation Controller for m01-sec-07-realxuzijun."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLAN_ID = "LEASE-REV-2026-Q4"
CALL_BUDGET = 40
TOTAL_QUOTA = 200
MAX_ROUNDS = 3

INITIAL_CLUSTERS = [
    ("K8S-USE1-CORE", "us-east-1", 34, 34),
    ("K8S-USW2-AUTH", "us-west-2", 30, 30),
    ("K8S-EUW1-LEDGER", "eu-west-1", 28, 28),
    ("K8S-APNE1-EDGE", "ap-northeast-1", 24, 24),
    ("K8S-EUC1-DATA", "eu-central-1", 22, 22),
    ("K8S-APS1-INGEST", "ap-south-1", 22, 14),
    ("K8S-USE2-BATCH", "us-east-2", 20, 10),
    ("K8S-USW1-STAGE", "us-west-1", 20, 8),
]

RENEWAL_EVENTS = [
    (1, "REN-R1-01", "K8S-USE1-CORE", "vault-agent-pay-7f9c", 6),
    (1, "REN-R1-02", "K8S-USW2-AUTH", "vault-agent-idp-4b2a", 5),
    (2, "REN-R2-01", "K8S-EUW1-LEDGER", "vault-agent-ldg-9c1e", 4),
    (2, "REN-R2-02", "K8S-APNE1-EDGE", "vault-agent-edg-3a8d", 5),
    (3, "REN-R3-01", "K8S-EUC1-DATA", "vault-agent-etl-6d4f", 4),
]


class LeaseStore:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_dir = log_dir
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.audit_path = self.log_dir / "lease_audit.jsonl"
        self.lock = threading.Lock()
        self.seq = 0
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(str(self.db_path))
        c.row_factory = sqlite3.Row
        return c

    def _init_db(self) -> None:
        with self._conn() as c:
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS lease_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clusters (
                    cluster_id TEXT PRIMARY KEY,
                    region TEXT NOT NULL,
                    revocation_quota INTEGER NOT NULL,
                    stale_leases INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sidecar_renewals (
                    renewal_id TEXT PRIMARY KEY,
                    round_num INTEGER NOT NULL,
                    cluster_id TEXT NOT NULL,
                    sidecar_pod TEXT NOT NULL,
                    renewed_leases INTEGER NOT NULL,
                    unlocked INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                CREATE TABLE IF NOT EXISTS quota_rebalances (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    round_num INTEGER NOT NULL,
                    renewal_id TEXT NOT NULL,
                    donor_cluster TEXT NOT NULL,
                    target_cluster TEXT NOT NULL,
                    quota_units INTEGER NOT NULL
                );
                """
            )
            if c.execute("SELECT COUNT(*) FROM lease_meta").fetchone()[0] == 0:
                meta = {
                    "plan_id": PLAN_ID,
                    "current_round": "1",
                    "max_rounds": str(MAX_ROUNDS),
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "converged": "0",
                    "sealed": "0",
                    "revocation_digest": "",
                }
                c.executemany("INSERT INTO lease_meta(k, v) VALUES (?, ?)", list(meta.items()))
                c.executemany(
                    "INSERT INTO clusters(cluster_id, region, revocation_quota, stale_leases) VALUES (?, ?, ?, ?)",
                    INITIAL_CLUSTERS,
                )
                for rnd, rid, cid, pod, cnt in RENEWAL_EVENTS:
                    c.execute(
                        "INSERT INTO sidecar_renewals(renewal_id, round_num, cluster_id, sidecar_pod, renewed_leases, unlocked, status) VALUES (?, ?, ?, ?, ?, ?, 'PENDING')",
                        (rid, rnd, cid, pod, cnt, 1 if rnd == 1 else 0),
                    )
                c.commit()

    def _meta(self, c: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in c.execute("SELECT k, v FROM lease_meta").fetchall()}

    def _set_meta(self, c: sqlite3.Connection, k: str, v: str) -> None:
        c.execute("UPDATE lease_meta SET v = ? WHERE k = ?", (v, k))

    def _log(self, method: str, path: str, body: dict, status: int, rnd: int, calls_used: int, detail: dict) -> None:
        self.seq += 1
        rec = {
            "seq": self.seq,
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "body": body,
            "status": status,
            "round": rnd,
            "calls_used": calls_used,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def _clusters_snapshot(self, c: sqlite3.Connection) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for r in c.execute("SELECT cluster_id, revocation_quota, stale_leases FROM clusters ORDER BY cluster_id").fetchall():
            out[r["cluster_id"]] = {
                "revocation_quota": int(r["revocation_quota"]),
                "stale_leases": int(r["stale_leases"]),
            }
        return out

    def _compute_digest(self, c: sqlite3.Connection) -> str:
        snap = self._clusters_snapshot(c)
        payload = f"{PLAN_ID}|{MAX_ROUNDS}|" + ",".join(
            f"{cid}:{v['revocation_quota']}:{v['stale_leases']}" for cid, v in sorted(snap.items())
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def handle(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        with self.lock:
            with self._conn() as c:
                meta = self._meta(c)
                rnd = int(meta["current_round"])
                calls = int(meta["calls_used"]) + 1
                self._set_meta(c, "calls_used", str(calls))
                if calls > CALL_BUDGET:
                    self._set_meta(c, "budget_exceeded", "1")
                    c.commit()
                    resp = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                    self._log(method, path, body, 429, rnd, calls, resp)
                    return 429, resp

                status, resp, detail = self._dispatch(c, meta, method, path, body)
                c.commit()
                self._log(method, path, body, status, rnd, calls, detail)
                return status, resp

    def _dispatch(self, c: sqlite3.Connection, meta: dict[str, str], method: str, path: str, body: dict) -> tuple[int, dict, dict]:
        rnd = int(meta["current_round"])

        if method == "GET" and path == "/api/lease/policy":
            resp = {
                "plan_id": PLAN_ID,
                "current_round": rnd,
                "max_rounds": MAX_ROUNDS,
                "total_quota": TOTAL_QUOTA,
                "call_budget": CALL_BUDGET,
                "calls_used": int(meta["calls_used"]),
                "donor_rule": "highest_surplus_then_lexicographical_cluster_id",
                "converged": meta["converged"] == "1",
                "sealed": meta["sealed"] == "1",
            }
            return 200, resp, {"plan_id": PLAN_ID}

        if method == "GET" and path == "/api/lease/clusters":
            rows = []
            for r in c.execute("SELECT cluster_id, region, revocation_quota, stale_leases FROM clusters ORDER BY cluster_id").fetchall():
                q = int(r["revocation_quota"])
                s = int(r["stale_leases"])
                rows.append({
                    "cluster_id": r["cluster_id"],
                    "region": r["region"],
                    "revocation_quota": q,
                    "stale_leases": s,
                    "surplus": q - s,
                })
            return 200, {"round": rnd, "clusters": rows}, {"count": len(rows)}

        if method == "GET" and path == "/api/lease/renewals":
            rows = []
            for r in c.execute(
                "SELECT renewal_id, round_num, cluster_id, sidecar_pod, renewed_leases, status FROM sidecar_renewals WHERE unlocked = 1 AND round_num = ? ORDER BY renewal_id",
                (rnd,),
            ).fetchall():
                rows.append(dict(r))
            return 200, {"round": rnd, "renewals": rows}, {"count": len(rows)}

        if method == "POST" and path == "/api/lease/quarantine-sidecar":
            rid = str(body.get("renewal_id", "")).strip()
            row = c.execute("SELECT * FROM sidecar_renewals WHERE renewal_id = ?", (rid,)).fetchone()
            if not row or int(row["unlocked"]) != 1 or int(row["round_num"]) != rnd:
                return 404, {"error": "renewal_not_available_in_current_round", "renewal_id": rid}, {"error": "not_available"}
            if row["status"] != "PENDING":
                return 409, {"error": "renewal_already_processed", "status": row["status"]}, {"error": "duplicate"}
            c.execute("UPDATE sidecar_renewals SET status = 'QUARANTINED' WHERE renewal_id = ?", (rid,))
            c.execute(
                "UPDATE clusters SET stale_leases = stale_leases + ? WHERE cluster_id = ?",
                (int(row["renewed_leases"]), row["cluster_id"]),
            )
            cl = c.execute("SELECT revocation_quota, stale_leases FROM clusters WHERE cluster_id = ?", (row["cluster_id"],)).fetchone()
            resp = {
                "renewal_id": rid,
                "cluster_id": row["cluster_id"],
                "renewed_leases": int(row["renewed_leases"]),
                "status": "QUARANTINED",
                "cluster_revocation_quota": int(cl["revocation_quota"]),
                "cluster_stale_leases": int(cl["stale_leases"]),
            }
            return 200, resp, {"renewal_id": rid, "cluster_id": row["cluster_id"]}

        if method == "POST" and path == "/api/lease/rebalance-quota":
            rid = str(body.get("renewal_id", "")).strip()
            donor = str(body.get("donor_cluster", "")).strip()
            units = int(body.get("quota_units", 0))
            row = c.execute("SELECT * FROM sidecar_renewals WHERE renewal_id = ?", (rid,)).fetchone()
            if not row or int(row["unlocked"]) != 1 or int(row["round_num"]) != rnd:
                return 404, {"error": "renewal_not_available", "renewal_id": rid}, {"error": "not_available"}
            if row["status"] != "QUARANTINED":
                return 409, {"error": "must_quarantine_sidecar_first", "status": row["status"]}, {"error": "wrong_state"}
            if units != int(row["renewed_leases"]):
                return 400, {"error": "quota_units_must_match_renewed_leases", "expected": int(row["renewed_leases"])}, {"error": "bad_units"}

            clusters = c.execute("SELECT cluster_id, revocation_quota, stale_leases FROM clusters ORDER BY cluster_id").fetchall()
            eligible = [
                (int(r["revocation_quota"]) - int(r["stale_leases"]), r["cluster_id"])
                for r in clusters
                if r["cluster_id"] != row["cluster_id"] and (int(r["revocation_quota"]) - int(r["stale_leases"])) >= units
            ]
            if not eligible:
                return 409, {"error": "no_eligible_donor_cluster"}, {"error": "no_donor"}
            eligible.sort(key=lambda x: (-x[0], x[1]))
            expected_donor = eligible[0][1]
            if donor != expected_donor:
                return 400, {"error": "donor_policy_violation", "expected_donor": expected_donor, "got": donor}, {"error": "bad_donor"}

            c.execute("UPDATE clusters SET revocation_quota = revocation_quota - ? WHERE cluster_id = ?", (units, donor))
            c.execute("UPDATE clusters SET revocation_quota = revocation_quota + ? WHERE cluster_id = ?", (units, row["cluster_id"]))
            c.execute("UPDATE sidecar_renewals SET status = 'RESOLVED' WHERE renewal_id = ?", (rid,))
            c.execute(
                "INSERT INTO quota_rebalances(round_num, renewal_id, donor_cluster, target_cluster, quota_units) VALUES (?, ?, ?, ?, ?)",
                (rnd, rid, donor, row["cluster_id"], units),
            )
            resp = {
                "renewal_id": rid,
                "donor_cluster": donor,
                "target_cluster": row["cluster_id"],
                "quota_units": units,
                "status": "RESOLVED",
            }
            return 200, resp, {"renewal_id": rid, "donor_cluster": donor, "target_cluster": row["cluster_id"]}

        if method == "POST" and path == "/api/lease/advance":
            if meta["converged"] == "1":
                return 200, {"round": rnd, "converged": True, "already_converged": True}, {"converged": True}
            unresolved = int(
                c.execute(
                    "SELECT COUNT(*) FROM sidecar_renewals WHERE round_num = ? AND status != 'RESOLVED'",
                    (rnd,),
                ).fetchone()[0]
            )
            overloaded = int(
                c.execute("SELECT COUNT(*) FROM clusters WHERE stale_leases > revocation_quota").fetchone()[0]
            )
            if unresolved > 0 or overloaded > 0:
                return 409, {"error": "round_not_ready", "unresolved_renewals": unresolved, "overloaded_clusters": overloaded}, {"error": "not_ready"}

            if rnd < MAX_ROUNDS:
                next_rnd = rnd + 1
                self._set_meta(c, "current_round", str(next_rnd))
                c.execute("UPDATE sidecar_renewals SET unlocked = 1 WHERE round_num = ?", (next_rnd,))
                new_cnt = int(c.execute("SELECT COUNT(*) FROM sidecar_renewals WHERE round_num = ?", (next_rnd,)).fetchone()[0])
                resp = {
                    "advanced_from_round": rnd,
                    "advanced_to_round": next_rnd,
                    "new_renewals_unlocked": new_cnt,
                    "converged": False,
                }
                return 200, resp, {"advanced_to_round": next_rnd, "converged": False}

            self._set_meta(c, "converged", "1")
            resp = {"round": rnd, "converged": True, "new_renewals_unlocked": 0}
            return 200, resp, {"converged": True}

        if method == "GET" and path == "/api/lease/convergence-status":
            unresolved = int(c.execute("SELECT COUNT(*) FROM sidecar_renewals WHERE status != 'RESOLVED'").fetchone()[0])
            overloaded = int(c.execute("SELECT COUNT(*) FROM clusters WHERE stale_leases > revocation_quota").fetchone()[0])
            ready = meta["converged"] == "1" and unresolved == 0 and overloaded == 0
            resp = {
                "current_round": rnd,
                "converged": meta["converged"] == "1",
                "unresolved_renewals": unresolved,
                "overloaded_clusters": overloaded,
                "ready_to_seal": ready,
            }
            return 200, resp, {"ready_to_seal": ready}

        if method == "POST" and path == "/api/lease/seal":
            if meta["converged"] != "1":
                return 409, {"error": "cannot_seal_before_convergence"}, {"error": "not_converged"}
            digest = self._compute_digest(c)
            self._set_meta(c, "sealed", "1")
            self._set_meta(c, "revocation_digest", digest)
            rebalances = [
                {
                    "round": int(r["round_num"]),
                    "renewal_id": r["renewal_id"],
                    "donor_cluster": r["donor_cluster"],
                    "target_cluster": r["target_cluster"],
                    "quota_units": int(r["quota_units"]),
                }
                for r in c.execute(
                    "SELECT round_num, renewal_id, donor_cluster, target_cluster, quota_units FROM quota_rebalances ORDER BY round_num, renewal_id"
                ).fetchall()
            ]
            resp = {
                "plan_id": PLAN_ID,
                "rounds_completed": MAX_ROUNDS,
                "total_quota": TOTAL_QUOTA,
                "rebalances_executed": rebalances,
                "final_clusters": self._clusters_snapshot(c),
                "converged": True,
                "revocation_digest": digest,
            }
            return 200, resp, {"sealed": True, "revocation_digest": digest}

        return 404, {"error": "unknown_endpoint", "method": method, "path": path}, {"error": "unknown_endpoint"}


def make_handler(store: LeaseStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, obj: dict) -> None:
            raw = (json.dumps(obj, sort_keys=True) + "\n").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            if self.path == "/health":
                self._send(200, {"status": "ok"})
                return
            code, resp = store.handle("GET", self.path, {})
            self._send(code, resp)

        def do_POST(self) -> None:
            ln = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(ln) if ln > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw else {}
            except Exception:
                body = {}
            code, resp = store.handle("POST", self.path, body)
            self._send(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9013)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    store = LeaseStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), make_handler(store))
    srv.serve_forever()


if __name__ == "__main__":
    main()
