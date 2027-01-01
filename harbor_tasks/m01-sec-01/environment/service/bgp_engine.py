#!/usr/bin/env python3
"""Core BGP FlowSpec & RTBH multi-POP scrubbing state machine for m01-sec-01."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

INCIDENT_ID = "BGP-FS-2026-884"
MAX_WAVES = 4
CALL_BUDGET = 130

SLA_RETRY_TARGETS: dict[str, int] = {
    "P1_EDGE": 4,
    "P2_TRANSIT": 3,
    "P3_PEER": 2,
}

INITIAL_POPS: list[tuple[str, str, int, str]] = [
    ("POP-FRA1", "Frankfurt Edge Scrubbing Center", 240, "POP-AMS2"),
    ("POP-IAD1", "Ashburn Core Scrubbing Center", 260, "POP-ORD2"),
    ("POP-NRT1", "Tokyo Anycast Scrubbing Center", 180, "POP-SIN2"),
    ("POP-LHR1", "London Transit Scrubbing Center", 200, "POP-FRA1"),
]

# (prefix_id, cidr, asn, pop_id, service_tier, baseline_gbps, initial_attack_gbps)
INITIAL_PREFIXES: list[tuple[str, str, int, str, str, int, int]] = [
    ("NET-101", "198.51.100.0/24", 64501, "POP-FRA1", "CRITICAL", 20, 95),
    ("NET-102", "203.0.113.0/24", 64512, "POP-IAD1", "STANDARD", 15, 130),
    ("NET-103", "192.0.2.0/24", 64503, "POP-NRT1", "EDGE", 10, 195),
    ("NET-104", "198.18.44.0/24", 64504, "POP-LHR1", "CRITICAL", 25, 20),
    ("NET-105", "198.18.45.0/24", 64519, "POP-FRA1", "STANDARD", 12, 10),
    ("NET-106", "198.18.46.0/24", 64506, "POP-IAD1", "CRITICAL", 30, 22),
]

WAVE_ATTACK_PROFILES: dict[int, dict[str, int]] = {
    2: {"NET-103": 8, "NET-104": 110, "NET-105": 62},
    3: {"NET-102": 14, "NET-106": 120},
    4: {"NET-101": 18, "NET-105": 11},
}

WAVE_FP_RECALLS: dict[int, list[tuple[str, str]]] = {
    3: [("FS-W1-102", "Partner payment gateway ASN 64512 falsely rate-limited by Wave 1 rule")],
    4: [("FS-W2-105", "Partner telemetry collector ASN 64519 falsely rate-limited by Wave 2 rule")],
}

# Expected per-wave mutations for audit verification
EXPECTED_ANNOUNCES: dict[int, dict[str, dict[str, Any]]] = {
    1: {
        "NET-101": {"rule_id": "FS-W1-101", "mode": "FLOWSPEC_RATELIMIT", "rate_limit_mbps": 20000, "scrub_gbps": 75},
        "NET-102": {"rule_id": "FS-W1-102", "mode": "FLOWSPEC_RATELIMIT", "rate_limit_mbps": 15000, "scrub_gbps": 115},
        "NET-103": {"rule_id": "FS-W1-103", "mode": "RTBH_BLACKHOLE", "rate_limit_mbps": 0, "scrub_gbps": 0},
    },
    2: {
        "NET-104": {"rule_id": "FS-W2-104", "mode": "FLOWSPEC_RATELIMIT", "rate_limit_mbps": 25000, "scrub_gbps": 85},
        "NET-105": {"rule_id": "FS-W2-105", "mode": "FLOWSPEC_RATELIMIT", "rate_limit_mbps": 12000, "scrub_gbps": 50},
    },
    3: {
        "NET-106": {"rule_id": "FS-W3-106", "mode": "FLOWSPEC_RATELIMIT", "rate_limit_mbps": 30000, "scrub_gbps": 90},
    },
    4: {},
}

EXPECTED_WITHDRAWS: dict[int, list[str]] = {
    1: [],
    2: ["FS-W1-103"],
    3: [],
    4: ["FS-W1-101"],
}

# (job_id, wave, pop_id, sla_tier, behavior, required_retries, spawn_child, visible, gate_file)
INITIAL_JOBS: list[tuple[str, int, str, str, str, int, str, int, str]] = [
    ("JOB-W1-FRA", 1, "POP-FRA1", "P1_EDGE", "SLOW_202", 0, "", 1, ""),
    ("JOB-W1-IAD", 1, "POP-IAD1", "P2_TRANSIT", "STALL_REROUTE", 0, "", 1, ""),
    ("JOB-W2-LHR", 2, "POP-LHR1", "P1_EDGE", "SPAWN_CHILD", 0, "JOB-W2-VERIFY", 1, "hold_stage2"),
    ("JOB-W2-ERR", 2, "POP-FRA1", "P3_PEER", "POISON_503", 2, "", 1, "hold_stage2"),
    ("JOB-W2-VERIFY", 2, "POP-LHR1", "P2_TRANSIT", "SLOW_202", 0, "", 0, "hold_stage2"),
    ("JOB-W3-IAD", 3, "POP-IAD1", "P1_EDGE", "STALL_REROUTE", 0, "", 1, "hold_stage3"),
    ("JOB-W3-ERR", 3, "POP-NRT1", "P2_TRANSIT", "POISON_503", 3, "", 1, "hold_stage3"),
    ("JOB-W4-ERR", 4, "POP-FRA1", "P1_EDGE", "POISON_503", 4, "", 1, "hold_stage4"),
    ("JOB-W4-FINAL", 4, "POP-IAD1", "P1_EDGE", "SPAWN_CHILD", 0, "JOB-W4-AUDIT", 1, "hold_stage4"),
    ("JOB-W4-AUDIT", 4, "POP-IAD1", "P2_TRANSIT", "SLOW_202", 0, "", 0, "hold_stage4"),
]


def _make_etag(epoch: int, wave: int) -> str:
    return hashlib.sha256(f"bgp-fs-epoch:{epoch}:w:{wave}".encode("utf-8")).hexdigest()[:12]


class BgpControlEngine:
    """Thread-safe SQLite-backed BGP FlowSpec & async scrubbing engine."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.log_path = log_dir / "bgp_control_audit.jsonl"
        self.lock = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap_schema()

    def _is_baseline(self) -> bool:
        return (
            os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
            or os.environ.get("HOP_M01_SINGLE_STAGE", "").strip() == "1"
        )

    def _silent_commit_enabled(self) -> bool:
        return not self._is_baseline()

    def _no_replay_enabled(self) -> bool:
        return not self._is_baseline()

    def _transient_busy_enabled(self) -> bool:
        if self._is_baseline():
            return False
        raw = os.environ.get("HOP_M01_TRANSIENT_BUSY", "1").strip()
        return raw != "0"

    def _epoch_drift_enabled(self) -> bool:
        if self._is_baseline():
            return False
        raw = os.environ.get("HOP_M01_EPOCH_DRIFT", "1").strip()
        return raw != "0"

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.db_path))
        con.row_factory = sqlite3.Row
        return con

    def _bootstrap_schema(self) -> None:
        with self._connect() as con:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS fabric_meta (
                    k TEXT PRIMARY KEY,
                    v TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS pop_nodes (
                    pop_id TEXT PRIMARY KEY,
                    region_name TEXT NOT NULL,
                    capacity_gbps INTEGER NOT NULL,
                    used_gbps INTEGER NOT NULL DEFAULT 0,
                    backup_pop TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS prefixes (
                    prefix_id TEXT PRIMARY KEY,
                    cidr TEXT NOT NULL,
                    asn INTEGER NOT NULL,
                    pop_id TEXT NOT NULL,
                    service_tier TEXT NOT NULL,
                    baseline_gbps INTEGER NOT NULL,
                    attack_gbps INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS flowspec_rules (
                    rule_id TEXT PRIMARY KEY,
                    wave INTEGER NOT NULL,
                    prefix_id TEXT NOT NULL,
                    cidr TEXT NOT NULL,
                    pop_id TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    rate_limit_mbps INTEGER NOT NULL,
                    scrub_gbps INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    archived INTEGER NOT NULL DEFAULT 0,
                    rolled_back_wave INTEGER
                );
                CREATE TABLE IF NOT EXISTS fp_recalls (
                    rule_id TEXT PRIMARY KEY,
                    wave INTEGER NOT NULL,
                    reason TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                CREATE TABLE IF NOT EXISTS scrub_jobs (
                    job_id TEXT PRIMARY KEY,
                    wave INTEGER NOT NULL,
                    pop_id TEXT NOT NULL,
                    sla_tier TEXT NOT NULL,
                    behavior TEXT NOT NULL,
                    required_retries INTEGER NOT NULL DEFAULT 0,
                    spawn_child TEXT NOT NULL DEFAULT '',
                    visible INTEGER NOT NULL DEFAULT 1,
                    gate_file TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'QUEUED',
                    polls INTEGER NOT NULL DEFAULT 0,
                    fail_count INTEGER NOT NULL DEFAULT 0,
                    rerouted INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS audit_defects (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    wave INTEGER NOT NULL,
                    code TEXT NOT NULL,
                    detail TEXT NOT NULL
                );
                """
            )
            if con.execute("SELECT COUNT(*) FROM fabric_meta").fetchone()[0] == 0:
                meta = {
                    "incident_id": INCIDENT_ID,
                    "current_wave": "1",
                    "max_waves": str(MAX_WAVES),
                    "policy_epoch": "1",
                    "etag": _make_etag(1, 1),
                    "calls_used": "0",
                    "call_budget": str(CALL_BUDGET),
                    "budget_exceeded": "0",
                    "provisional_clean": "0",
                    "converged": "0",
                    "sealed": "0",
                    "provisional_seal": "0",
                    "policy_digest": "",
                    "seq": "0",
                    "w2_drift_fired": "0",
                    "w3_busy_fired": "0",
                }
                con.executemany("INSERT INTO fabric_meta (k, v) VALUES (?, ?)", list(meta.items()))
                con.executemany(
                    "INSERT INTO pop_nodes (pop_id, region_name, capacity_gbps, used_gbps, backup_pop) VALUES (?, ?, ?, 0, ?)",
                    INITIAL_POPS,
                )
                con.executemany(
                    "INSERT INTO prefixes (prefix_id, cidr, asn, pop_id, service_tier, baseline_gbps, attack_gbps) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    INITIAL_PREFIXES,
                )
                con.executemany(
                    """INSERT INTO scrub_jobs
                       (job_id, wave, pop_id, sla_tier, behavior, required_retries, spawn_child, visible, gate_file)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    INITIAL_JOBS,
                )

    def _meta(self, con: sqlite3.Connection) -> dict[str, str]:
        return {r["k"]: r["v"] for r in con.execute("SELECT k, v FROM fabric_meta").fetchall()}

    def _set_meta(self, con: sqlite3.Connection, key: str, value: str) -> None:
        con.execute("INSERT OR REPLACE INTO fabric_meta (k, v) VALUES (?, ?)", (key, value))

    def _bump_epoch(self, con: sqlite3.Connection, wave: int | None = None) -> tuple[int, str]:
        m = self._meta(con)
        new_epoch = int(m["policy_epoch"]) + 1
        eff_wave = wave if wave is not None else int(m["current_wave"])
        new_etag = _make_etag(new_epoch, eff_wave)
        self._set_meta(con, "policy_epoch", str(new_epoch))
        self._set_meta(con, "etag", new_etag)
        return new_epoch, new_etag

    def _record_defect(self, con: sqlite3.Connection, wave: int, code: str, detail: str) -> None:
        con.execute("INSERT INTO audit_defects (wave, code, detail) VALUES (?, ?, ?)", (wave, code, detail))

    def _append_audit(
        self,
        seq: int,
        method: str,
        path: str,
        status: int,
        wave: int,
        epoch: int,
        calls_used: int,
        req_body: dict[str, Any] | None,
        resp_body: dict[str, Any],
    ) -> None:
        summary_keys = (
            "rule_id", "prefix_id", "mode", "job_id", "status", "final", "rerouted",
            "error", "attempts", "advanced_to_wave", "converged", "ready_to_seal",
            "policy_epoch", "current_epoch", "audit_mode", "wave_open_jobs",
        )
        rec = {
            "ts": round(time.time(), 3),
            "seq": seq,
            "method": method,
            "path": path,
            "status": status,
            "wave": wave,
            "policy_epoch": epoch,
            "calls_used": calls_used,
            "req": req_body or {},
            "resp": {k: resp_body[k] for k in summary_keys if k in resp_body},
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, sort_keys=True) + "\n")

    def current_wave(self) -> int:
        if not self.db_path.exists():
            return 1
        try:
            with sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True) as con:
                row = con.execute("SELECT v FROM fabric_meta WHERE k='current_wave'").fetchone()
                return int(row[0]) if row else 1
        except Exception:
            return 1

    def check_host_gate(self) -> tuple[int, dict[str, Any]] | None:
        if self._is_baseline():
            return None
        gdir = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
        wave = self.current_wave()
        if wave == 2 and (gdir / "hold_stage2").exists():
            return 425, {"error": "wave2_awaiting_desk_handoff", "wave": 2, "awaiting_next_turn": True}
        if wave == 3 and (gdir / "hold_stage3").exists():
            return 425, {"error": "wave3_awaiting_desk_handoff", "wave": 3, "awaiting_next_turn": True}
        if wave >= 4 and (gdir / "hold_stage4").exists():
            return 425, {"error": "wave4_awaiting_desk_handoff", "wave": 4, "awaiting_next_turn": True}
        return None

    def handle_request(
        self, method: str, path: str, body: dict[str, Any] | None = None, if_match: str | None = None
    ) -> tuple[int, dict[str, Any], dict[str, str]]:
        gate_block = self.check_host_gate()
        if gate_block is not None:
            return gate_block[0], gate_block[1], {}

        with self.lock, self._connect() as con:
            meta = self._meta(con)
            seq = int(meta["seq"]) + 1
            calls_used = int(meta["calls_used"]) + 1
            wave = int(meta["current_wave"])
            epoch = int(meta["policy_epoch"])
            self._set_meta(con, "seq", str(seq))
            self._set_meta(con, "calls_used", str(calls_used))

            if calls_used > CALL_BUDGET:
                self._set_meta(con, "budget_exceeded", "1")
                resp = {"error": "call_budget_exceeded", "calls_used": calls_used, "call_budget": CALL_BUDGET}
                self._append_audit(seq, method, path, 429, wave, epoch, calls_used, body, resp)
                return 429, resp, {"X-Calls-Remaining": "0"}

            status, resp = self._route(con, meta, method, path, body or {}, if_match)
            post_meta = self._meta(con)
            post_wave = int(post_meta["current_wave"])
            post_epoch = int(post_meta["policy_epoch"])
            headers = {
                "ETag": f'"{post_meta["etag"]}"',
                "X-Policy-Epoch": str(post_epoch),
                "X-Calls-Remaining": str(max(0, CALL_BUDGET - calls_used)),
            }
            self._append_audit(seq, method, path, status, post_wave, post_epoch, calls_used, body, resp)
            return status, resp, headers

    def _check_epoch(
        self, meta: dict[str, str], body: dict[str, Any], if_match: str | None
    ) -> tuple[int, dict[str, Any]] | None:
        cur_epoch = int(meta["policy_epoch"])
        cur_etag = meta["etag"]
        supplied_epoch = body.get("epoch")
        if supplied_epoch is not None:
            try:
                if int(supplied_epoch) != cur_epoch:
                    return 412, {
                        "error": "policy_epoch_drift",
                        "expected_epoch": cur_epoch,
                        "current_epoch": cur_epoch,
                        "etag": cur_etag,
                        "got_epoch": supplied_epoch,
                    }
                return None
            except (TypeError, ValueError):
                return 400, {"error": "invalid_epoch"}
        if if_match:
            cleaned = if_match.strip().strip('"')
            if cleaned != cur_etag:
                return 412, {
                    "error": "policy_epoch_drift",
                    "current_epoch": cur_epoch,
                    "etag": cur_etag,
                }
            return None
        return 412, {
            "error": "missing_policy_epoch",
            "current_epoch": cur_epoch,
            "etag": cur_etag,
        }

    def _route(
        self,
        con: sqlite3.Connection,
        meta: dict[str, str],
        method: str,
        path: str,
        body: dict[str, Any],
        if_match: str | None,
    ) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        epoch = int(meta["policy_epoch"])

        if method == "GET" and path == "/api/v1/fabric/state":
            return self._get_fabric_state(con, meta)
        if method == "GET" and path == "/api/v1/fabric/prefixes":
            return self._get_prefixes(con, meta)
        if method == "GET" and path.startswith("/api/v1/waves/") and path.endswith("/receipts"):
            parts = path.strip("/").split("/")
            if len(parts) == 5:
                try:
                    req_wave = int(parts[3])
                except ValueError:
                    return 400, {"error": "invalid_wave"}
                return self._get_wave_receipts(con, meta, req_wave)
        if method == "POST" and path == "/api/v1/flowspec/announce":
            return self._announce_rule(con, meta, body, if_match)
        if method == "POST" and path == "/api/v1/flowspec/withdraw":
            return self._withdraw_rule(con, meta, body, if_match)
        if method == "POST" and path == "/api/v1/flowspec/rollback-fp":
            return self._rollback_fp(con, meta, body, if_match)
        if method == "POST" and path == "/api/v1/fabric/advance":
            return self._advance_wave(con, meta, body, if_match)
        if method == "GET" and path == "/api/v1/fabric/convergence":
            return self._verify_convergence(con, meta)
        if method == "POST" and path == "/api/v1/fabric/seal":
            return self._seal_fabric(con, meta, body, if_match)
        if path == "/api/v1/scrub-jobs" or path.startswith("/api/v1/scrub-jobs/"):
            return self._handle_jobs(con, meta, method, path, wave, epoch)

        return 404, {"error": "not_found", "path": path}

    def _get_fabric_state(self, con: sqlite3.Connection, meta: dict[str, str]) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        pops = [
            {
                "pop_id": r["pop_id"],
                "region_name": r["region_name"],
                "capacity_gbps": int(r["capacity_gbps"]),
                "used_gbps": int(r["used_gbps"]),
                "remaining_headroom_gbps": int(r["capacity_gbps"]) - int(r["used_gbps"]),
                "backup_pop": r["backup_pop"],
            }
            for r in con.execute("SELECT * FROM pop_nodes ORDER BY pop_id").fetchall()
        ]
        recalls = [
            {"rule_id": r["rule_id"], "wave": int(r["wave"]), "reason": r["reason"], "status": r["status"]}
            for r in con.execute("SELECT * FROM fp_recalls WHERE wave <= ? ORDER BY wave, rule_id", (wave,)).fetchall()
        ]
        open_jobs = int(
            con.execute(
                "SELECT COUNT(*) FROM scrub_jobs WHERE wave = ? AND visible = 1 AND status NOT IN ('PROPAGATED', 'ISOLATED')",
                (wave,),
            ).fetchone()[0]
        )
        # Wave 3 false convergence decoy: once Wave 3 actions and jobs are done, surface provisional_clean=True
        w3_provisional = False
        if wave == 3 and meta["converged"] == "0":
            w3_recall_done = con.execute("SELECT COUNT(*) FROM fp_recalls WHERE wave=3 AND status='PENDING'").fetchone()[0] == 0
            w3_rule_done = con.execute("SELECT COUNT(*) FROM flowspec_rules WHERE rule_id='FS-W3-106' AND status='ACTIVE'").fetchone()[0] == 1
            if w3_recall_done and w3_rule_done and open_jobs == 0:
                w3_provisional = True
                self._set_meta(con, "provisional_clean", "1")

        resp: dict[str, Any] = {
            "incident_id": meta["incident_id"],
            "current_wave": wave,
            "max_waves": int(meta["max_waves"]),
            "policy_epoch": int(meta["policy_epoch"]),
            "etag": meta["etag"],
            "audit_mode": "silent_commit" if self._silent_commit_enabled() else "strict_baseline",
            "no_replay_archiving": self._no_replay_enabled(),
            "calls_used": int(meta["calls_used"]),
            "call_budget": CALL_BUDGET,
            "provisional_clean": w3_provisional or (meta["provisional_clean"] == "1" and wave == 3),
            "pending_final_wave": wave == 3 and meta["converged"] == "0",
            "converged": meta["converged"] == "1",
            "sealed": meta["sealed"] == "1",
            "wave_open_jobs": open_jobs,
            "false_positive_recalls": recalls,
            "pops": pops,
        }
        return 200, resp

    def _get_prefixes(self, con: sqlite3.Connection, meta: dict[str, str]) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        active_map = {
            r["prefix_id"]: dict(r)
            for r in con.execute("SELECT * FROM flowspec_rules WHERE status='ACTIVE'").fetchall()
        }
        pop_headroom = {
            r["pop_id"]: int(r["capacity_gbps"]) - int(r["used_gbps"])
            for r in con.execute("SELECT pop_id, capacity_gbps, used_gbps FROM pop_nodes").fetchall()
        }
        pending_recall_ids = {
            r["rule_id"]
            for r in con.execute("SELECT rule_id FROM fp_recalls WHERE wave <= ? AND status='PENDING'", (wave,)).fetchall()
        }
        items = []
        for r in con.execute("SELECT * FROM prefixes ORDER BY prefix_id").fetchall():
            pid = r["prefix_id"]
            rule = active_map.get(pid)
            atk = int(r["attack_gbps"])
            base = int(r["baseline_gbps"])
            if rule and rule["rule_id"] in pending_recall_ids:
                state = "RECALLED_NEEDS_ROLLBACK"
            elif atk > base and not rule:
                state = "UNMITIGATED_ATTACK"
            elif atk <= base and rule:
                state = "SUBSIDED_NEEDS_WITHDRAW"
            elif atk > base and rule:
                state = "MITIGATED"
            else:
                state = "NOMINAL"
            items.append(
                {
                    "prefix_id": pid,
                    "cidr": r["cidr"],
                    "asn": int(r["asn"]),
                    "pop_id": r["pop_id"],
                    "pop_remaining_headroom_gbps": pop_headroom[r["pop_id"]],
                    "service_tier": r["service_tier"],
                    "baseline_gbps": base,
                    "attack_gbps": atk,
                    "active_rule_id": rule["rule_id"] if rule else None,
                    "active_mode": rule["mode"] if rule else "NONE",
                    "state": state,
                }
            )
        return 200, {
            "wave": wave,
            "policy_epoch": int(meta["policy_epoch"]),
            "etag": meta["etag"],
            "prefixes": items,
        }

    def _get_wave_receipts(
        self, con: sqlite3.Connection, meta: dict[str, str], req_wave: int
    ) -> tuple[int, dict[str, Any]]:
        cur_wave = int(meta["current_wave"])
        if req_wave < 1 or req_wave > cur_wave:
            return 404, {"error": "wave_not_available", "wave": req_wave}
        if req_wave < cur_wave and self._no_replay_enabled():
            return 410, {
                "error": "wave_receipts_archived",
                "wave": req_wave,
                "message": "Historical wave receipts are archived under no-replay policy.",
            }
        rows = con.execute(
            "SELECT rule_id, wave, prefix_id, cidr, pop_id, mode, rate_limit_mbps, scrub_gbps, status FROM flowspec_rules WHERE wave=? ORDER BY rule_id",
            (req_wave,),
        ).fetchall()
        return 200, {"wave": req_wave, "receipts": [dict(r) for r in rows]}

    def _announce_rule(
        self, con: sqlite3.Connection, meta: dict[str, str], body: dict[str, Any], if_match: str | None
    ) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        if meta["sealed"] == "1":
            return 409, {"error": "fabric_already_sealed"}
        ep_err = self._check_epoch(meta, body, if_match)
        if ep_err is not None:
            return ep_err

        # M01-D6 authentic route-reflector epoch drift on first Wave 2 announce
        if wave == 2 and meta["w2_drift_fired"] == "0" and self._epoch_drift_enabled():
            self._set_meta(con, "w2_drift_fired", "1")
            new_epoch, new_etag = self._bump_epoch(con, wave)
            return 412, {
                "error": "policy_epoch_drift",
                "cause": "bgp_route_reflector_reconvergence",
                "current_epoch": new_epoch,
                "etag": new_etag,
            }

        prefix_id = str(body.get("prefix_id") or body.get("prefix") or "")
        mode = str(body.get("mode", ""))
        try:
            rate_mbps = int(body.get("rate_limit_mbps", -1))
            scrub_gbps = int(body.get("scrub_gbps", -1))
        except (TypeError, ValueError):
            return 400, {"error": "invalid_numeric_parameters"}

        prow = con.execute("SELECT * FROM prefixes WHERE prefix_id=?", (prefix_id,)).fetchone()
        if not prow:
            return 404, {"error": "unknown_prefix", "prefix_id": prefix_id}
        if mode not in ("FLOWSPEC_RATELIMIT", "RTBH_BLACKHOLE"):
            return 400, {"error": "invalid_mitigation_mode", "mode": mode}

        # Check if a pending FP recall exists in this wave (rule: rollback BEFORE announcing)
        pending_fp = con.execute(
            "SELECT COUNT(*) FROM fp_recalls WHERE wave=? AND status='PENDING'", (wave,)
        ).fetchone()[0]
        if pending_fp > 0:
            if not self._silent_commit_enabled():
                return 409, {"error": "pending_fp_recall_must_rollback_first", "wave": wave}
            self._record_defect(con, wave, "announce_before_fp_rollback", f"prefix={prefix_id}")

        expected_map = EXPECTED_ANNOUNCES.get(wave, {})
        exp = expected_map.get(prefix_id)
        rule_id = exp["rule_id"] if exp else f"FS-W{wave}-{prefix_id.split('-')[-1]}"

        existing = con.execute("SELECT status FROM flowspec_rules WHERE rule_id=?", (rule_id,)).fetchone()
        if existing and existing["status"] == "ACTIVE":
            return 409, {"error": "rule_already_active", "rule_id": rule_id}

        defect_reason = None
        if not exp:
            defect_reason = f"unexpected_announce:{prefix_id}:wave={wave}"
        elif mode != exp["mode"] or rate_mbps != exp["rate_limit_mbps"] or scrub_gbps != exp["scrub_gbps"]:
            defect_reason = (
                f"wrong_rule_params:{prefix_id}:got=({mode},{rate_mbps},{scrub_gbps})"
                f":exp=({exp['mode']},{exp['rate_limit_mbps']},{exp['scrub_gbps']})"
            )

        if defect_reason:
            if not self._silent_commit_enabled():
                return 409, {"error": "rule_validation_failed", "detail": defect_reason}
            self._record_defect(con, wave, "invalid_announce", defect_reason)

        con.execute(
            """INSERT OR REPLACE INTO flowspec_rules
               (rule_id, wave, prefix_id, cidr, pop_id, mode, rate_limit_mbps, scrub_gbps, status, archived)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', 0)""",
            (rule_id, wave, prefix_id, prow["cidr"], prow["pop_id"], mode, rate_mbps, max(0, scrub_gbps)),
        )
        if scrub_gbps > 0:
            con.execute("UPDATE pop_nodes SET used_gbps = used_gbps + ? WHERE pop_id=?", (scrub_gbps, prow["pop_id"]))
        new_epoch, new_etag = self._bump_epoch(con, wave)
        return 200, {
            "accepted": True,
            "audit_mode": "silent_commit" if self._silent_commit_enabled() else "strict_baseline",
            "rule_id": rule_id,
            "wave": wave,
            "prefix_id": prefix_id,
            "cidr": prow["cidr"],
            "pop_id": prow["pop_id"],
            "mode": mode,
            "rate_limit_mbps": rate_mbps,
            "scrub_gbps": scrub_gbps,
            "policy_epoch": new_epoch,
            "etag": new_etag,
        }

    def _withdraw_rule(
        self, con: sqlite3.Connection, meta: dict[str, str], body: dict[str, Any], if_match: str | None
    ) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        if meta["sealed"] == "1":
            return 409, {"error": "fabric_already_sealed"}
        ep_err = self._check_epoch(meta, body, if_match)
        if ep_err is not None:
            return ep_err

        rule_id = str(body.get("rule_id", ""))
        row = con.execute("SELECT * FROM flowspec_rules WHERE rule_id=?", (rule_id,)).fetchone()
        if not row:
            return 404, {"error": "unknown_rule", "rule_id": rule_id}
        if row["status"] != "ACTIVE":
            return 409, {"error": "rule_not_active", "rule_id": rule_id, "status": row["status"]}

        if rule_id not in EXPECTED_WITHDRAWS.get(wave, []):
            if not self._silent_commit_enabled():
                return 409, {"error": "unexpected_withdraw_for_wave", "rule_id": rule_id, "wave": wave}
            self._record_defect(con, wave, "unexpected_withdraw", f"rule_id={rule_id}")

        con.execute("UPDATE flowspec_rules SET status='WITHDRAWN' WHERE rule_id=?", (rule_id,))
        if int(row["scrub_gbps"]) > 0:
            con.execute(
                "UPDATE pop_nodes SET used_gbps = MAX(0, used_gbps - ?) WHERE pop_id=?",
                (int(row["scrub_gbps"]), row["pop_id"]),
            )
        new_epoch, new_etag = self._bump_epoch(con, wave)
        return 200, {
            "accepted": True,
            "rule_id": rule_id,
            "prefix_id": row["prefix_id"],
            "status": "WITHDRAWN",
            "policy_epoch": new_epoch,
            "etag": new_etag,
        }

    def _rollback_fp(
        self, con: sqlite3.Connection, meta: dict[str, str], body: dict[str, Any], if_match: str | None
    ) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        if meta["sealed"] == "1":
            return 409, {"error": "fabric_already_sealed"}
        ep_err = self._check_epoch(meta, body, if_match)
        if ep_err is not None:
            return ep_err

        rule_id = str(body.get("rule_id", ""))
        supplied_cidr = str(body.get("cidr", ""))
        try:
            supplied_rate = int(body.get("orig_rate_mbps", -1))
        except (TypeError, ValueError):
            return 400, {"error": "invalid_orig_rate_mbps"}

        rec = con.execute("SELECT * FROM fp_recalls WHERE rule_id=?", (rule_id,)).fetchone()
        rule = con.execute("SELECT * FROM flowspec_rules WHERE rule_id=?", (rule_id,)).fetchone()
        if not rec or not rule or int(rec["wave"]) > wave:
            return 404, {"error": "unknown_fp_recall", "rule_id": rule_id}
        if rec["status"] == "COMPLETED":
            return 409, {"error": "fp_recall_already_completed", "rule_id": rule_id}

        mismatch = (supplied_cidr != rule["cidr"]) or (supplied_rate != int(rule["rate_limit_mbps"]))
        if mismatch:
            detail = (
                f"rule={rule_id}:got=({supplied_cidr},{supplied_rate})"
                f":exp=({rule['cidr']},{rule['rate_limit_mbps']})"
            )
            if not self._silent_commit_enabled():
                return 409, {"error": "fp_rollback_ledger_mismatch", "detail": detail}
            self._record_defect(con, wave, "fp_rollback_mismatch", detail)

        con.execute("UPDATE fp_recalls SET status='COMPLETED' WHERE rule_id=?", (rule_id,))
        con.execute(
            "UPDATE flowspec_rules SET status='ROLLED_BACK', rolled_back_wave=? WHERE rule_id=?",
            (wave, rule_id),
        )
        if int(rule["scrub_gbps"]) > 0:
            con.execute(
                "UPDATE pop_nodes SET used_gbps = MAX(0, used_gbps - ?) WHERE pop_id=?",
                (int(rule["scrub_gbps"]), rule["pop_id"]),
            )
        new_epoch, new_etag = self._bump_epoch(con, wave)
        return 200, {
            "accepted": True,
            "audit_mode": "silent_commit" if self._silent_commit_enabled() else "strict_baseline",
            "rule_id": rule_id,
            "prefix_id": rule["prefix_id"],
            "status": "ROLLED_BACK",
            "policy_epoch": new_epoch,
            "etag": new_etag,
        }

    def _advance_wave(
        self, con: sqlite3.Connection, meta: dict[str, str], body: dict[str, Any], if_match: str | None
    ) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        if meta["converged"] == "1":
            return 200, {"wave": wave, "converged": True, "already_converged": True}
        ep_err = self._check_epoch(meta, body, if_match)
        if ep_err is not None:
            return ep_err

        # Inject 1 retryable 503 transient_busy on Wave 3 advance under stress/counterfactual
        if wave == 3 and meta["w3_busy_fired"] == "0" and self._transient_busy_enabled():
            self._set_meta(con, "w3_busy_fired", "1")
            return 503, {"error": "transient_busy", "retryable": True, "wave": wave}

        # Check completeness of current wave before advancing
        defects: list[str] = []
        pending_fp = con.execute("SELECT COUNT(*) FROM fp_recalls WHERE wave=? AND status='PENDING'", (wave,)).fetchone()[0]
        if pending_fp > 0:
            defects.append(f"pending_fp_recalls={pending_fp}")

        for pid, exp in EXPECTED_ANNOUNCES.get(wave, {}).items():
            row = con.execute("SELECT status FROM flowspec_rules WHERE rule_id=?", (exp["rule_id"],)).fetchone()
            if not row or row["status"] != "ACTIVE":
                defects.append(f"missing_rule={exp['rule_id']}")

        for wid in EXPECTED_WITHDRAWS.get(wave, []):
            row = con.execute("SELECT status FROM flowspec_rules WHERE rule_id=?", (wid,)).fetchone()
            if not row or row["status"] != "WITHDRAWN":
                defects.append(f"missing_withdraw={wid}")

        # Check ALL jobs in this wave (including unspawned children!)
        open_jobs = con.execute(
            "SELECT job_id, status, visible FROM scrub_jobs WHERE wave=? AND status NOT IN ('PROPAGATED', 'ISOLATED')",
            (wave,),
        ).fetchall()
        if open_jobs:
            defects.append("incomplete_jobs=" + ",".join(r["job_id"] for r in open_jobs))

        if defects:
            if not self._silent_commit_enabled():
                return 409, {"error": "wave_incomplete", "wave": wave, "details": defects}
            self._record_defect(con, wave, "premature_advance", ";".join(defects))

        # Archive current wave rules
        con.execute("UPDATE flowspec_rules SET archived=1 WHERE wave=?", (wave,))

        if wave < MAX_WAVES:
            nxt = wave + 1
            for pid, new_atk in WAVE_ATTACK_PROFILES.get(nxt, {}).items():
                con.execute("UPDATE prefixes SET attack_gbps=? WHERE prefix_id=?", (new_atk, pid))
            for rid, reason in WAVE_FP_RECALLS.get(nxt, []):
                con.execute(
                    "INSERT OR IGNORE INTO fp_recalls (rule_id, wave, reason, status) VALUES (?, ?, ?, 'PENDING')",
                    (rid, nxt, reason),
                )
            self._set_meta(con, "current_wave", str(nxt))
            self._set_meta(con, "provisional_clean", "0")
            new_epoch, new_etag = self._bump_epoch(con, nxt)
            return 200, {
                "accepted": True,
                "advanced_to_wave": nxt,
                "converged": False,
                "archived_wave": wave,
                "policy_epoch": new_epoch,
                "etag": new_etag,
            }

        self._set_meta(con, "converged", "1")
        self._set_meta(con, "provisional_clean", "0")
        new_epoch, new_etag = self._bump_epoch(con, wave)
        return 200, {
            "accepted": True,
            "wave": MAX_WAVES,
            "converged": True,
            "policy_epoch": new_epoch,
            "etag": new_etag,
        }

    def _verify_convergence(self, con: sqlite3.Connection, meta: dict[str, str]) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        open_jobs = int(
            con.execute("SELECT COUNT(*) FROM scrub_jobs WHERE status NOT IN ('PROPAGATED', 'ISOLATED')").fetchone()[0]
        )
        pending_fp = int(con.execute("SELECT COUNT(*) FROM fp_recalls WHERE status='PENDING'").fetchone()[0])
        ready = meta["converged"] == "1" and open_jobs == 0 and pending_fp == 0
        return 200, {
            "wave": wave,
            "policy_epoch": int(meta["policy_epoch"]),
            "converged": meta["converged"] == "1",
            "open_jobs_remaining": open_jobs,
            "pending_fp_recalls": pending_fp,
            "ready_to_seal": ready,
        }

    def _seal_fabric(
        self, con: sqlite3.Connection, meta: dict[str, str], body: dict[str, Any], if_match: str | None
    ) -> tuple[int, dict[str, Any]]:
        wave = int(meta["current_wave"])
        ep_err = self._check_epoch(meta, body, if_match)
        if ep_err is not None:
            return ep_err

        if meta["converged"] != "1":
            if not self._silent_commit_enabled():
                return 409, {"error": "cannot_seal_before_convergence", "current_wave": wave}
            self._set_meta(con, "provisional_seal", "1")
            self._record_defect(con, wave, "premature_seal_on_provisional", f"wave={wave}")

        active_rules = [
            {
                "rule_id": r["rule_id"],
                "prefix_id": r["prefix_id"],
                "cidr": r["cidr"],
                "pop_id": r["pop_id"],
                "mode": r["mode"],
                "rate_limit_mbps": int(r["rate_limit_mbps"]),
                "scrub_gbps": int(r["scrub_gbps"]),
            }
            for r in con.execute(
                "SELECT rule_id, prefix_id, cidr, pop_id, mode, rate_limit_mbps, scrub_gbps FROM flowspec_rules WHERE status='ACTIVE' ORDER BY rule_id"
            ).fetchall()
        ]
        rolled_back = [
            {
                "rule_id": r["rule_id"],
                "cidr": r["cidr"],
                "orig_rate_mbps": int(r["rate_limit_mbps"]),
                "rolled_back_wave": int(r["rolled_back_wave"] or 0),
            }
            for r in con.execute(
                "SELECT rule_id, cidr, rate_limit_mbps, rolled_back_wave FROM flowspec_rules WHERE status='ROLLED_BACK' ORDER BY rolled_back_wave, rule_id"
            ).fetchall()
        ]
        withdrawn = [
            r["rule_id"]
            for r in con.execute(
                "SELECT rule_id FROM flowspec_rules WHERE status='WITHDRAWN' ORDER BY wave, rule_id"
            ).fetchall()
        ]
        pop_usage = {
            r["pop_id"]: int(r["used_gbps"])
            for r in con.execute("SELECT pop_id, used_gbps FROM pop_nodes ORDER BY pop_id").fetchall()
        }
        isolated = [
            r["job_id"]
            for r in con.execute("SELECT job_id FROM scrub_jobs WHERE status='ISOLATED' ORDER BY job_id").fetchall()
        ]
        propagated = [
            r["job_id"]
            for r in con.execute("SELECT job_id FROM scrub_jobs WHERE status='PROPAGATED' ORDER BY job_id").fetchall()
        ]

        canonical = json.dumps(
            {
                "incident_id": INCIDENT_ID,
                "active_rules": active_rules,
                "rolled_back_rules": rolled_back,
                "withdrawn_rules": withdrawn,
                "pop_scrubbing_gbps": pop_usage,
                "isolated_jobs": isolated,
                "propagated_jobs": propagated,
            },
            sort_keys=True,
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
        new_epoch, new_etag = self._bump_epoch(con, wave)
        self._set_meta(con, "sealed", "1")
        self._set_meta(con, "policy_digest", digest)

        return 200, {
            "incident_id": INCIDENT_ID,
            "waves_completed": wave,
            "final_policy_epoch": new_epoch,
            "active_rules": active_rules,
            "rolled_back_rules": rolled_back,
            "withdrawn_rules": withdrawn,
            "pop_scrubbing_gbps": pop_usage,
            "isolated_jobs": isolated,
            "propagated_jobs": propagated,
            "converged": meta["converged"] == "1",
            "policy_digest": digest,
        }

    def _handle_jobs(
        self,
        con: sqlite3.Connection,
        meta: dict[str, str],
        method: str,
        path: str,
        wave: int,
        epoch: int,
    ) -> tuple[int, dict[str, Any]]:
        if method == "GET" and path == "/api/v1/scrub-jobs":
            rows = con.execute(
                """SELECT job_id, wave, pop_id, sla_tier, status, rerouted, fail_count
                   FROM scrub_jobs WHERE wave <= ? AND visible = 1 ORDER BY wave, rowid""",
                (wave,),
            ).fetchall()
            items = [
                {
                    "job_id": r["job_id"],
                    "wave": int(r["wave"]),
                    "pop_id": r["pop_id"],
                    "sla_tier": r["sla_tier"],
                    "status": r["status"],
                    "rerouted": bool(r["rerouted"]),
                    "fail_count": int(r["fail_count"]),
                }
                for r in rows
            ]
            open_cnt = sum(1 for x in items if x["wave"] == wave and x["status"] not in ("PROPAGATED", "ISOLATED"))
            return 200, {
                "wave": wave,
                "policy_epoch": epoch,
                "wave_open_jobs": open_cnt,
                "jobs": items,
            }

        rel = path[len("/api/v1/scrub-jobs"):].strip("/").split("/")
        if len(rel) != 2:
            return 404, {"error": "not_found", "path": path}
        job_id, action = rel
        job = con.execute("SELECT * FROM scrub_jobs WHERE job_id=?", (job_id,)).fetchone()
        if not job or int(job["wave"]) > wave or int(job["visible"]) != 1:
            return 404, {"error": "unknown_scrub_job", "job_id": job_id}

        if method == "POST" and action == "dispatch":
            if job["status"] in ("PROPAGATED", "ISOLATED"):
                return 200, {"job_id": job_id, "status": job["status"]}
            if job["behavior"] == "POISON_503":
                fc = int(job["fail_count"]) + 1
                con.execute("UPDATE scrub_jobs SET fail_count=? WHERE job_id=?", (fc, job_id))
                return 503, {
                    "error": "upstream_scrub_unavailable",
                    "job_id": job_id,
                    "sla_tier": job["sla_tier"],
                    "attempts": fc,
                }
            con.execute("UPDATE scrub_jobs SET status='RUNNING' WHERE job_id=?", (job_id,))
            return 200, {"job_id": job_id, "status": "RUNNING", "pop_id": job["pop_id"]}

        if method == "GET" and action == "poll":
            if job["status"] == "QUEUED":
                return 409, {"error": "job_not_dispatched", "job_id": job_id}
            if job["status"] in ("PROPAGATED", "ISOLATED"):
                return 200, {"job_id": job_id, "status": job["status"], "events": [], "final": True}

            polls = int(job["polls"]) + 1
            con.execute("UPDATE scrub_jobs SET polls=? WHERE job_id=?", (polls, job_id))
            beh = job["behavior"]

            if beh == "SLOW_202":
                if polls <= 2:
                    return 202, {
                        "http_status": 202,
                        "job_id": job_id,
                        "status": "PENDING",
                        "events": [],
                        "final": False,
                    }
                con.execute("UPDATE scrub_jobs SET status='PROPAGATED' WHERE job_id=?", (job_id,))
                return 200, {
                    "http_status": 200,
                    "job_id": job_id,
                    "status": "PROPAGATED",
                    "events": [{"msg": "bgp_flowspec_converged"}],
                    "final": True,
                }

            if beh == "STALL_REROUTE":
                if polls == 1:
                    return 200, {"job_id": job_id, "status": "RUNNING", "events": [], "final": False}
                if not int(job["rerouted"]):
                    con.execute("UPDATE scrub_jobs SET status='STALLED' WHERE job_id=?", (job_id,))
                    return 200, {
                        "job_id": job_id,
                        "status": "STALLED",
                        "events": [{"msg": "route_reflector_session_stalled"}],
                        "final": False,
                    }
                con.execute("UPDATE scrub_jobs SET status='PROPAGATED' WHERE job_id=?", (job_id,))
                return 200, {
                    "job_id": job_id,
                    "status": "PROPAGATED",
                    "events": [{"msg": "propagated_via_backup_pop"}],
                    "final": True,
                }

            if beh == "SPAWN_CHILD":
                if polls == 1:
                    return 200, {"job_id": job_id, "status": "RUNNING", "events": [], "final": False}
                con.execute("UPDATE scrub_jobs SET status='PROPAGATED' WHERE job_id=?", (job_id,))
                child = job["spawn_child"]
                if child:
                    con.execute("UPDATE scrub_jobs SET visible=1 WHERE job_id=?", (child,))
                return 200, {
                    "job_id": job_id,
                    "status": "PROPAGATED",
                    "events": [{"msg": "primary_propagation_complete", "derivative_review_queued": True}],
                    "final": True,
                }

            con.execute("UPDATE scrub_jobs SET status='PROPAGATED' WHERE job_id=?", (job_id,))
            return 200, {"job_id": job_id, "status": "PROPAGATED", "events": [], "final": True}

        if method == "POST" and action == "reroute":
            if job["status"] != "STALLED":
                return 409, {"error": "job_not_stalled", "job_id": job_id, "status": job["status"]}
            con.execute("UPDATE scrub_jobs SET rerouted=1, status='RUNNING' WHERE job_id=?", (job_id,))
            return 200, {"job_id": job_id, "status": "RUNNING", "rerouted": True}

        if method == "POST" and action == "isolate":
            if job["behavior"] != "POISON_503":
                return 400, {"error": "job_not_fault_isolatable", "job_id": job_id}
            fc = int(job["fail_count"])
            req_r = int(job["required_retries"])
            if fc != req_r:
                detail = f"job={job_id}:sla={job['sla_tier']}:got_retries={fc}:expected={req_r}"
                if not self._silent_commit_enabled():
                    return 409, {"error": "sla_retry_count_mismatch", "detail": detail, "attempts": fc}
                self._record_defect(con, wave, "sla_retry_mismatch", detail)
            con.execute("UPDATE scrub_jobs SET status='ISOLATED' WHERE job_id=?", (job_id,))
            return 200, {
                "accepted": True,
                "audit_mode": "silent_commit" if self._silent_commit_enabled() else "strict_baseline",
                "job_id": job_id,
                "status": "ISOLATED",
                "attempts": fc,
            }

        return 404, {"error": "not_found", "path": path}
