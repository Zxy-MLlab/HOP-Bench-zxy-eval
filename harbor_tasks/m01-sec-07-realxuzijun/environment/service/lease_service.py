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
CALL_BUDGET = 24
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



# --- HOP-Bench M01 Native Host Gate Helper ---
def _hop_current_stage(db_path: Path) -> int:
    if not db_path.exists():
        return 1
    try:
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as _con:
            _row = _con.execute("SELECT v FROM lease_meta WHERE k = ?", ("current_round",)).fetchone()
            return int(_row[0]) if _row else 1
    except Exception:
        return 1

def _hop_gate_block(db_path: Path):
    import os as _os
    gdir = Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
    if not (gdir / "hold_stage2").exists() and not (gdir / "hold_stage3").exists():
        return None
    cur = _hop_current_stage(db_path)
    if cur == 2 and (gdir / "hold_stage2").exists():
        return 425, {"error": "stage2_awaiting_desk_handoff", "stage": 2, "awaiting_next_turn": True}
    if cur >= 3 and (gdir / "hold_stage3").exists():
        return 425, {"error": "stage3_awaiting_desk_handoff", "stage": 3, "awaiting_next_turn": True}
    return None


# --- HOP-Bench M01 Mechanism-X Async Queue Layer (/api/lease/revoke-tickets) ---
_HOP_QPATH = '/api/lease/revoke-tickets'
_HOP_Q_TKS = [
    ('KEY-W2-PKI', 1, "hold_stage2", "NORMAL_2STEP"),
    ('KEY-W1-SSH', 1, "", "STALL_REROUTE"),
    ('KEY-W2-ERR', 2, "hold_stage2", "POISON_503"),
    ('KEY-W3-SEAL', 3, "hold_stage3", "NORMAL_2STEP"),
]
_HOP_Q_ADV_PATHS = ['/api/lease/advance']
_HOP_Q_FIN_PATHS = ['/api/lease/seal']
_HOP_Q_RPC_ADV = []
_HOP_Q_RPC_FIN = []
_HOP_Q_BUDGET = 26

class _HopAsyncQueue:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "async_queue_audit.jsonl"
        self.lock = threading.Lock()
        log_dir.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS hop_async_tickets (
                    ticket_id TEXT PRIMARY KEY, visible_stage INTEGER NOT NULL,
                    gate_file TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
                    polls INTEGER NOT NULL DEFAULT 0, fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS hop_async_meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
            """)
            if c.execute("SELECT COUNT(*) FROM hop_async_tickets").fetchone()[0] == 0:
                c.executemany(
                    "INSERT INTO hop_async_tickets(ticket_id, visible_stage, gate_file, mode, status) VALUES (?, ?, ?, ?, 'QUEUED')",
                    _HOP_Q_TKS,
                )
                c.executemany("INSERT OR IGNORE INTO hop_async_meta(k, v) VALUES (?, ?)", [("seq", "0"), ("calls", "0"), ("budget_exceeded", "0")])

    def _gate_exists(self, gf: str) -> bool:
        import os as _os
        return bool(gf) and (Path(_os.environ.get("HOP_GATE_DIR", "/run/hop-gates")) / gf).exists()

    def _log(self, seq: int, method: str, path: str, status: int, resp: dict, calls: int) -> None:
        rec = {"seq": seq, "method": method, "path": path, "status": status, "calls": calls,
                "resp": {k: resp.get(k) for k in ("ticket_id", "status", "final", "rerouted", "error", "attempts") if k in resp}}
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def stage_prereq_error(self, kind: str, cur_stage: int) -> tuple[int, dict] | None:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            st_map = {r["ticket_id"]: r["status"] for r in c.execute("SELECT ticket_id, status FROM hop_async_tickets").fetchall()}
            if kind == "advance" and cur_stage == 1 and st_map.get('KEY-W1-SSH') != "SETTLED":
                return 409, {"error": "stage1_async_ticket_incomplete", "ticket_id": 'KEY-W1-SSH', "queue": _HOP_QPATH}
            if kind == "advance" and cur_stage == 2 and (st_map.get('KEY-W2-PKI') != "SETTLED" or st_map.get('KEY-W2-ERR') != "QUARANTINED"):
                return 409, {"error": "stage2_async_tickets_incomplete", "queue": _HOP_QPATH}
            if kind == "finalize" and (st_map.get('KEY-W1-SSH') != "SETTLED" or st_map.get('KEY-W2-PKI') != "SETTLED" or st_map.get('KEY-W2-ERR') != "QUARANTINED" or st_map.get('KEY-W3-SEAL') != "SETTLED"):
                return 409, {"error": "stage3_async_ticket_incomplete", "ticket_id": 'KEY-W3-SEAL', "queue": _HOP_QPATH}
        return None

    def handle(self, method: str, path: str, cur_stage: int) -> tuple[int, dict, int]:
        with self.lock, sqlite3.connect(self.db_path) as c:
            c.row_factory = sqlite3.Row
            seq = int(c.execute("SELECT v FROM hop_async_meta WHERE k='seq'").fetchone()[0]) + 1
            calls = int(c.execute("SELECT v FROM hop_async_meta WHERE k='calls'").fetchone()[0]) + 1
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='seq'", (str(seq),))
            c.execute("UPDATE hop_async_meta SET v=? WHERE k='calls'", (str(calls),))
            if calls > _HOP_Q_BUDGET:
                c.execute("UPDATE hop_async_meta SET v='1' WHERE k='budget_exceeded'")
                resp = {"error": "async_queue_budget_exceeded", "budget": _HOP_Q_BUDGET, "calls": calls}
                self._log(seq, method, path, 429, resp, calls)
                return 429, resp, 0
            st, resp = self._dispatch(c, method, path, cur_stage)
            self._log(seq, method, path, st, resp, calls)
            return st, resp, max(0, _HOP_Q_BUDGET - calls)

    def _dispatch(self, c: sqlite3.Connection, method: str, path: str, cur_stage: int) -> tuple[int, dict]:
        if method == "GET" and path == _HOP_QPATH:
            rows = [{"ticket_id": r["ticket_id"], "status": r["status"], "rerouted": bool(r["rerouted"])}
                    for r in c.execute("SELECT ticket_id, status, rerouted FROM hop_async_tickets WHERE visible_stage <= ? ORDER BY rowid ASC", (cur_stage,)).fetchall()]
            return 200, {"stage": cur_stage, "tickets": rows, "queue_budget": _HOP_Q_BUDGET}
        rel = path[len(_HOP_QPATH):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        tid, act = rel
        tk = c.execute("SELECT * FROM hop_async_tickets WHERE ticket_id=?", (tid,)).fetchone()
        if not tk or int(tk["visible_stage"]) > cur_stage:
            return 404, {"error": "unknown_ticket", "ticket_id": tid}
        if tk["gate_file"] and self._gate_exists(tk["gate_file"]):
            return 425, {"error": "ticket_stage_awaiting_desk_handoff", "ticket_id": tid, "awaiting_next_turn": True}
        if tid == 'KEY-W2-PKI' and cur_stage < 2:
            return 409, {"error": "stage2_not_yet_active", "ticket_id": tid}
        if method == "POST" and act == "process":
            if tk["status"] in ("SETTLED", "QUARANTINED"):
                return 200, {"ticket_id": tid, "status": tk["status"]}
            if tk["mode"] == "POISON_503":
                fc = int(tk["fail_count"]) + 1
                c.execute("UPDATE hop_async_tickets SET fail_count=? WHERE ticket_id=?", (fc, tid))
                return 503, {"error": "downstream_gateway_unavailable", "ticket_id": tid, "attempts": fc}
            c.execute("UPDATE hop_async_tickets SET status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING"}
        if method == "GET" and act == "events":
            if tk["status"] == "QUEUED":
                return 409, {"error": "ticket_not_started", "ticket_id": tid}
            if tk["status"] == "SETTLED":
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "already_settled"}], "final": True}
            polls = int(tk["polls"]) + 1
            c.execute("UPDATE hop_async_tickets SET polls=? WHERE ticket_id=?", (polls, tid))
            if tk["mode"] == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
                if not int(tk["rerouted"]):
                    c.execute("UPDATE hop_async_tickets SET status='STALLED' WHERE ticket_id=?", (tid,))
                    return 200, {"ticket_id": tid, "status": "STALLED", "events": [{"msg": "worker_lane_stalled"}], "final": False}
                c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
                return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled_via_backup"}], "final": True}
            if polls == 1:
                return 200, {"ticket_id": tid, "status": "PROCESSING", "events": [], "final": False}
            c.execute("UPDATE hop_async_tickets SET status='SETTLED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "SETTLED", "events": [{"msg": "settled"}], "final": True}
        if method == "POST" and act == "reroute":
            if tk["status"] != "STALLED":
                return 409, {"error": "ticket_not_stalled", "ticket_id": tid}
            c.execute("UPDATE hop_async_tickets SET rerouted=1, status='PROCESSING' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "PROCESSING", "rerouted": True}
        if method == "POST" and act == "quarantine":
            if tk["mode"] != "POISON_503":
                return 400, {"error": "ticket_not_poison", "ticket_id": tid}
            if int(tk["fail_count"]) < 3:
                return 409, {"error": "insufficient_failure_retries", "ticket_id": tid, "attempts": int(tk["fail_count"])}
            c.execute("UPDATE hop_async_tickets SET status='QUARANTINED' WHERE ticket_id=?", (tid,))
            return 200, {"ticket_id": tid, "status": "QUARANTINED"}
        return 404, {"error": "not_found", "path": path}

def _hop_wrap_handler(base_cls, db_path: Path, log_dir: Path | None = None):
    _q = _HopAsyncQueue(db_path, log_dir or Path("/var/log/hop"))
    class GatedHandler(base_cls):
        def _send_hop_json(self, code: int, obj: dict, rem: int | None = None) -> None:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            if rem is not None:
                self.send_header("X-Async-Queue-Remaining", str(rem))
            self.end_headers()
            self.wfile.write(raw)

        def _hop_check(self, method: str) -> bool:
            p = self.path.split("?", 1)[0]
            if p == "/health":
                return False
            blk = _hop_gate_block(db_path)
            if blk is not None:
                self._send_hop_json(blk[0], blk[1])
                return True
            if p == _HOP_QPATH or p.startswith(_HOP_QPATH + "/"):
                cur = _hop_current_stage(db_path)
                # Read and discard body if POST
                if method == "POST":
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    if ln > 0:
                        self.rfile.read(ln)
                code, obj, rem = _q.handle(method, p, cur)
                self._send_hop_json(code, obj, rem)
                return True
            if method == "POST":
                cur = _hop_current_stage(db_path)
                if p in _HOP_Q_ADV_PATHS:
                    err = _q.stage_prereq_error("advance", cur)
                    if err is not None:
                        ln = int(self.headers.get("Content-Length", "0") or "0")
                        if ln > 0: self.rfile.read(ln)
                        self._send_hop_json(err[0], err[1])
                        return True
                elif p in _HOP_Q_FIN_PATHS:
                    err = _q.stage_prereq_error("finalize", cur)
                    if err is not None:
                        ln = int(self.headers.get("Content-Length", "0") or "0")
                        if ln > 0: self.rfile.read(ln)
                        self._send_hop_json(err[0], err[1])
                        return True
                elif p in ("/rpc", "/cmd") and (_HOP_Q_RPC_ADV or _HOP_Q_RPC_FIN):
                    # Peek RPC body by reading once and re-injecting into rfile via BytesIO!
                    import io as _io
                    ln = int(self.headers.get("Content-Length", "0") or "0")
                    raw_b = self.rfile.read(ln) if ln > 0 else b"{}"
                    try:
                        _obj = json.loads(raw_b.decode("utf-8")) if raw_b.strip() else {}
                    except Exception:
                        _obj = {}
                    cmd_name = str(_obj.get("cmd") or _obj.get("action") or "")
                    err = None
                    if cmd_name in _HOP_Q_RPC_ADV:
                        err = _q.stage_prereq_error("advance", cur)
                    elif cmd_name in _HOP_Q_RPC_FIN:
                        err = _q.stage_prereq_error("finalize", cur)
                    if err is not None:
                        self._send_hop_json(err[0], err[1])
                        return True
                    self.rfile = _io.BytesIO(raw_b)
            return False

        def do_GET(self):
            if self._hop_check("GET"):
                return
            return super().do_GET()

        def do_POST(self):
            if self._hop_check("POST"):
                return
            return super().do_POST()
    return GatedHandler

def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=9013)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    a = ap.parse_args()
    store = LeaseStore(a.db, a.log_dir)
    srv = ThreadingHTTPServer((a.host, a.port), _hop_wrap_handler(make_handler(store), a.db, a.log_dir))
    srv.serve_forever()


if __name__ == "__main__":
    main()
