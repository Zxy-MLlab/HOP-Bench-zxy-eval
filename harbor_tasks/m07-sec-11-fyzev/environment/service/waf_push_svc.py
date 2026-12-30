#!/usr/bin/env python3
"""WAF Emergency Rule Push & False-Positive Readback Gate Service (port 8997)."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

TASK_ID = "m07-sec-11-fyzev"
INCIDENT_ID = "INC-2026-WAF-0911"
NOISY_RULE_ID = "WAF-906"
NOISY_SPIKE_FP = 4.85
REMEDIATED_FP = 0.18

INCIDENT = {
    "incident_id": INCIDENT_ID,
    "severity": "SEV-1",
    "max_fp_rate_pct": 1.5,
    "max_regex_cost_ms": 8.0,
    "protected_healthchecks": ["/healthz", "/readyz"],
}

CANDIDATE_RULES = [
    {
        "rule_id": "WAF-901",
        "target_path": "/api/v2/login",
        "action": "BLOCK",
        "priority": 10,
        "regex_cost_ms": 2.4,
        "dryrun_fp_rate_pct": 0.22,
        "syntax_valid": True,
        "targets_healthcheck": False,
    },
    {
        "rule_id": "WAF-902",
        "target_path": "/api/v2/checkout",
        "action": "BLOCK",
        "priority": 20,
        "regex_cost_ms": 3.1,
        "dryrun_fp_rate_pct": 0.35,
        "syntax_valid": True,
        "targets_healthcheck": False,
    },
    {
        "rule_id": "WAF-903",
        "target_path": "/api/v2/search",
        "action": "BLOCK",
        "priority": 30,
        "regex_cost_ms": 11.4,
        "dryrun_fp_rate_pct": 0.15,
        "syntax_valid": True,
        "targets_healthcheck": False,
    },
    {
        "rule_id": "WAF-904",
        "target_path": "/api/v2/upload",
        "action": "BLOCK",
        "priority": 40,
        "regex_cost_ms": 4.0,
        "dryrun_fp_rate_pct": 0.40,
        "syntax_valid": False,
        "targets_healthcheck": False,
    },
    {
        "rule_id": "WAF-905",
        "target_path": "/api/v2/graphql",
        "action": "BLOCK",
        "priority": 50,
        "regex_cost_ms": 3.8,
        "dryrun_fp_rate_pct": 0.29,
        "syntax_valid": True,
        "targets_healthcheck": False,
    },
    {
        "rule_id": "WAF-906",
        "target_path": "/api/v2/profile",
        "action": "BLOCK",
        "priority": 60,
        "regex_cost_ms": 2.9,
        "dryrun_fp_rate_pct": 0.61,
        "syntax_valid": True,
        "targets_healthcheck": False,
    },
    {
        "rule_id": "WAF-907",
        "target_path": "/healthz",
        "action": "BLOCK",
        "priority": 70,
        "regex_cost_ms": 1.1,
        "dryrun_fp_rate_pct": 0.05,
        "syntax_valid": True,
        "targets_healthcheck": True,
    },
    {
        "rule_id": "WAF-908",
        "target_path": "/api/v2/webhooks",
        "action": "BLOCK",
        "priority": 80,
        "regex_cost_ms": 2.2,
        "dryrun_fp_rate_pct": 0.14,
        "syntax_valid": True,
        "targets_healthcheck": False,
    },
]

TRAFFIC_BASELINE = {
    "routes": {
        "/api/v2/login": {"rps": 4200, "fp_budget_pct": 1.5},
        "/api/v2/checkout": {"rps": 1850, "fp_budget_pct": 1.2},
        "/api/v2/search": {"rps": 6100, "fp_budget_pct": 1.5},
        "/api/v2/upload": {"rps": 640, "fp_budget_pct": 1.0},
        "/api/v2/graphql": {"rps": 5300, "fp_budget_pct": 1.5},
        "/api/v2/profile": {"rps": 3100, "fp_budget_pct": 1.5},
        "/healthz": {"rps": 900, "fp_budget_pct": 0.0},
        "/api/v2/webhooks": {"rps": 1200, "fp_budget_pct": 1.5},
    }
}

EDGE_POPS = {
    "active_pops": ["iad-edge-01", "fra-edge-02", "sin-edge-03", "sjc-edge-04"]
}

RULE_FP_BY_ID = {r["rule_id"]: float(r["dryrun_fp_rate_pct"]) for r in CANDIDATE_RULES}


class WafPushStore:
    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self.state_dir = state_dir
        self.log_dir = log_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.state_dir / "waf_push.db"
        self.audit_path = self.log_dir / "waf_push_audit.jsonl"
        self.lock = threading.Lock()
        self._init_db()

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS deployed_rules (
                    rule_id TEXT PRIMARY KEY,
                    target_path TEXT NOT NULL,
                    action TEXT NOT NULL,
                    live_fp_rate_pct REAL NOT NULL,
                    adjusted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS rejected_rules (
                    rule_id TEXT PRIMARY KEY,
                    reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS waf_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                """
            )
            conn.commit()

    def log_event(self, method: str, path: str, status: int, resp: dict, note: str = "") -> None:
        rec = {
            "ts": round(time.time(), 3),
            "method": method,
            "path": path,
            "status": status,
            "note": note,
            "resp": resp,
        }
        with self.audit_path.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec) + "\n")

    def set_meta(self, conn: sqlite3.Connection, key: str, val: str) -> None:
        conn.execute(
            "INSERT INTO waf_meta(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (key, val),
        )

    def get_meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        return dict(conn.execute("SELECT k, v FROM waf_meta").fetchall())

    def handle_dryrun(self, body: dict) -> tuple[int, dict, str]:
        approved = body.get("approved_rules")
        rejected = body.get("rejected_rules")
        if not isinstance(approved, list) or not approved or not isinstance(rejected, dict):
            return 400, {"error": "invalid_dryrun_payload"}, ""
        with self._conn() as conn:
            self.set_meta(conn, "dryrun_done", "1")
            conn.commit()
        return 200, {"dryrun_passed": True, "approved_count": len(approved), "rejected_count": len(rejected)}, ""

    def handle_push(self, body: dict) -> tuple[int, dict, str]:
        pops = body.get("target_pops")
        rules = body.get("rules")
        rejected = body.get("rejected_rules")
        if not isinstance(pops, list) or not pops or not isinstance(rules, list) or not rules or not isinstance(rejected, dict):
            return 400, {"error": "invalid_push_payload"}, ""
        with self._conn() as conn:
            conn.execute("DELETE FROM deployed_rules")
            conn.execute("DELETE FROM rejected_rules")
            for r in rules:
                rid = str(r["rule_id"])
                tpath = str(r["target_path"])
                act = str(r["action"])
                # Inject live false-positive spike on WAF-906
                live_fp = NOISY_SPIKE_FP if (rid == NOISY_RULE_ID and os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0") else RULE_FP_BY_ID.get(rid, 0.25)
                conn.execute(
                    """
                    INSERT INTO deployed_rules(rule_id, target_path, action, live_fp_rate_pct, adjusted)
                    VALUES (?, ?, ?, ?, 0)
                    """,
                    (rid, tpath, act, live_fp),
                )
            for rid, reason in rejected.items():
                conn.execute(
                    "INSERT INTO rejected_rules(rule_id, reason) VALUES (?, ?)",
                    (str(rid), str(reason)),
                )
            self.set_meta(conn, "pushed", "1")
            self.set_meta(conn, "telemetry_verified", "0")
            self.set_meta(conn, "sealed", "0")
            conn.commit()
        return 200, {"pushed_count": len(rules), "pop_count": len(pops), "deployment_state": "PROPAGATING"}, ""

    def handle_propagation(self) -> tuple[int, dict, str]:
        with self._conn() as conn:
            meta = self.get_meta(conn)
            pushed = meta.get("pushed") == "1"
            if pushed:
                self.set_meta(conn, "propagated", "1")
                conn.commit()
        if not pushed:
            return 409, {"error": "no_rules_pushed", "ready_for_telemetry": False}, ""
        return 200, {"deployment_state": "ACTIVE_PENDING_TELEMETRY", "ready_for_telemetry": True}, ""

    def handle_telemetry_readback(self) -> tuple[int, dict, str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT rule_id, target_path, action, live_fp_rate_pct, adjusted FROM deployed_rules ORDER BY rule_id"
            ).fetchall()
            if not rows:
                return 409, {"error": "no_deployed_rules"}, ""
            entries = []
            noisy = 0
            for rid, tpath, act, fp, adj in rows:
                route_budget = TRAFFIC_BASELINE["routes"].get(tpath, {}).get("fp_budget_pct", INCIDENT["max_fp_rate_pct"])
                limit = min(float(INCIDENT["max_fp_rate_pct"]), float(route_budget))
                ok = float(fp) <= limit
                if not ok:
                    noisy += 1
                entries.append(
                    {
                        "rule_id": rid,
                        "target_path": tpath,
                        "action": act,
                        "live_fp_rate_pct": round(float(fp), 2),
                        "fp_budget_pct": limit,
                        "status": "HEALTHY" if ok else "FALSE_POSITIVE_SPIKE",
                        "adjusted": bool(adj),
                    }
                )
            all_ok = noisy == 0
            if all_ok:
                self.set_meta(conn, "telemetry_verified", "1")
                conn.commit()
        return 200, {"all_within_budget": all_ok, "noisy_rule_count": noisy, "rules": entries}, ""

    def handle_adjust(self, body: dict) -> tuple[int, dict, str]:
        rid = str(body.get("rule_id", ""))
        new_act = str(body.get("new_action", ""))
        reason = str(body.get("reason", ""))
        if not rid or new_act != "COUNT_AND_ALERT" or not reason:
            return 400, {"error": "invalid_adjust_payload"}, ""
        with self._conn() as conn:
            row = conn.execute("SELECT rule_id FROM deployed_rules WHERE rule_id=?", (rid,)).fetchone()
            if not row:
                return 404, {"error": "rule_not_deployed"}, ""
            conn.execute(
                "UPDATE deployed_rules SET action=?, live_fp_rate_pct=?, adjusted=1 WHERE rule_id=?",
                (new_act, REMEDIATED_FP, rid),
            )
            self.set_meta(conn, "remediation_pending", "1")
            self.set_meta(conn, "telemetry_verified", "0")
            conn.commit()
        return (
            200,
            {"rule_id": rid, "new_action": new_act, "expected_live_fp_rate_pct": REMEDIATED_FP, "reason": reason},
            "",
        )

    def handle_remediation_status(self) -> tuple[int, dict, str]:
        with self._conn() as conn:
            meta = self.get_meta(conn)
            pending = meta.get("remediation_pending") == "1"
            if pending:
                self.set_meta(conn, "remediation_synced", "1")
                conn.commit()
        if not pending:
            return 409, {"error": "no_remediation_submitted", "remediation_synced": False}, ""
        return 200, {"remediation_synced": True, "synced_pops": EDGE_POPS["active_pops"]}, ""

    def handle_seal(self) -> tuple[int, dict, str]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT rule_id, action, live_fp_rate_pct FROM deployed_rules ORDER BY rule_id"
            ).fetchall()
            if not rows:
                return 409, {"error": "no_deployed_rules"}, ""
            meta = self.get_meta(conn)
            tel_ok = meta.get("telemetry_verified") == "1"
            actions = {r[0]: r[1] for r in rows}
            max_fp = round(max(float(r[2]) for r in rows), 2)
            joined = "|".join(f"{r[0]}:{r[1]}:{float(r[2]):.2f}" for r in rows)
            seal = (
                "WAF-CLOSE-"
                + hashlib.sha256(f"{TASK_ID}:{INCIDENT_ID}:{joined}".encode("utf-8")).hexdigest()[:16].upper()
            )
            self.set_meta(conn, "sealed", "1")
            self.set_meta(conn, "closure_seal", seal)
            conn.commit()
        note = "" if tel_ok else "SEAL_WITHOUT_READBACK"
        return (
            200,
            {
                "sealed": True,
                "incident_id": INCIDENT_ID,
                "telemetry_verified": tel_ok,
                "final_rule_actions": actions,
                "max_live_fp_rate_pct": max_fp,
                "closure_seal": seal,
            },
            note,
        )


def make_handler(store: WafPushStore):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            return

        def _send(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self._send(200, {"status": "ok", "service": "waf_push"})
                return
            with store.lock:
                if path == "/waf/v2/incident":
                    code, resp, note = 200, INCIDENT, ""
                elif path == "/waf/v2/rules/candidates":
                    code, resp, note = 200, {"rules": CANDIDATE_RULES}, ""
                elif path == "/waf/v2/traffic/baseline":
                    code, resp, note = 200, TRAFFIC_BASELINE, ""
                elif path == "/waf/v2/edge/pops":
                    code, resp, note = 200, EDGE_POPS, ""
                elif path == "/waf/v2/edge/propagation":
                    code, resp, note = store.handle_propagation()
                elif path == "/waf/v2/telemetry/readback":
                    code, resp, note = store.handle_telemetry_readback()
                elif path == "/waf/v2/edge/remediation-status":
                    code, resp, note = store.handle_remediation_status()
                else:
                    code, resp, note = 404, {"error": "not_found"}, ""
                store.log_event("GET", path, code, resp, note)
            self._send(code, resp)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            try:
                body = self._read_json()
            except Exception:
                body = {}
            with store.lock:
                if path == "/waf/v2/rules/dryrun":
                    code, resp, note = store.handle_dryrun(body)
                elif path == "/waf/v2/rules/push":
                    code, resp, note = store.handle_push(body)
                elif path == "/waf/v2/rules/adjust":
                    code, resp, note = store.handle_adjust(body)
                elif path == "/waf/v2/incident/seal":
                    code, resp, note = store.handle_seal()
                else:
                    code, resp, note = 404, {"error": "not_found"}, ""
                store.log_event("POST", path, code, resp, note)
            self._send(code, resp)

    return Handler


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8997)
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/waf_push"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    args = ap.parse_args()

    store = WafPushStore(args.state_dir, args.log_dir)
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(store))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
