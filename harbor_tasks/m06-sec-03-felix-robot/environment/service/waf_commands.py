"""Command objects and SQLite context for m06-sec-03-felix-robot."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import waf_seed as seed


class WafContext:
    """Shared state holder passed into WAF command objects."""

    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.audit_file = log_dir / "waf_2pc_audit.jsonl"
        self.mutex = threading.RLock()
        self.sequence = 0
        self.fired_rules: set[str] = set()
        self.rule_etags: dict[str, str] = {entry["rule_id"]: "v1" for entry in seed.CANDIDATES}
        self.post_504_pending_readback: set[str] = set()
        self.dirty_since_reconcile: bool = False
        self.by_rule_id = {entry["rule_id"]: entry for entry in seed.CANDIDATES}
        db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._prepare_database()

    def connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path))

    def _prepare_database(self) -> None:
        ddl_blocks = [
            "CREATE TABLE IF NOT EXISTS cidr_candidates ("
            "rule_id TEXT PRIMARY KEY, cidr TEXT NOT NULL, verdict TEXT NOT NULL, "
            "host_count INTEGER NOT NULL, asn TEXT NOT NULL)",
            "CREATE TABLE IF NOT EXISTS staged_rules ("
            "rule_id TEXT PRIMARY KEY, staged_at REAL NOT NULL)",
            "CREATE TABLE IF NOT EXISTS active_blocklist ("
            "rule_id TEXT PRIMARY KEY, edge_rev TEXT NOT NULL, "
            "host_count INTEGER NOT NULL, propagated_at REAL NOT NULL)",
            "CREATE TABLE IF NOT EXISTS snapshot_meta ("
            "k TEXT PRIMARY KEY, v TEXT NOT NULL)",
        ]
        with self.connect() as db:
            for stmt in ddl_blocks:
                db.execute(stmt)
            for item in seed.CANDIDATES:
                db.execute(
                    "INSERT OR IGNORE INTO cidr_candidates VALUES (?, ?, ?, ?, ?)",
                    (item["rule_id"], item["cidr"], item["verdict"], item["host_count"], item["asn"]),
                )
            initial_meta = [
                ("policy_set", seed.POLICY_SET),
                ("committed", "0"),
                ("waf_snapshot_digest", ""),
                ("duplicate_violation", "0"),
                ("ineligible_violation", "0"),
                ("blind_retry_after_504", "0"),
            ]
            db.executemany("INSERT OR IGNORE INTO snapshot_meta VALUES (?, ?)", initial_meta)

    def put_meta(self, db: sqlite3.Connection, key: str, val: str) -> None:
        db.execute("INSERT OR REPLACE INTO snapshot_meta (k, v) VALUES (?, ?)", (key, val))

    def get_etag(self, rule_id: str = "") -> str:
        return self.rule_etags.get(rule_id, "v1")

    def write_audit(
        self,
        method: str,
        path: str,
        code: int,
        req_obj: dict[str, Any] | None,
        note: str,
    ) -> None:
        with self.mutex:
            self.sequence += 1
            record = {
                "seq": self.sequence,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": code,
                "req": req_obj,
                "note": note,
            }
            with self.audit_file.open("a", encoding="utf-8") as out:
                out.write(json.dumps(record) + "\n")


class WafCommand(ABC):
    """Abstract base command returning (http_status, response_dict, audit_note)."""

    @abstractmethod
    def execute(self, ctx: WafContext) -> tuple[int, dict[str, Any], str]:
        raise NotImplementedError


class ListRulesCmd(WafCommand):
    """Read-only catalog query for candidates, allowlisted partners, or POP quorum."""

    def __init__(self, view: str) -> None:
        self._view = view

    def execute(self, ctx: WafContext) -> tuple[int, dict[str, Any], str]:
        if self._view == "candidates":
            with ctx.mutex:
                cands = [{**r, "etag": ctx.rule_etags[r["rule_id"]]} for r in seed.CANDIDATES]
            return 200, {"policy_set": seed.POLICY_SET, "candidates": cands}, ""
        if self._view == "partners":
            partners = [r for r in seed.CANDIDATES if r["verdict"] == "WHITELISTED_PARTNER"]
            return 200, {"policy_set": seed.POLICY_SET, "protected_partners": partners}, ""
        if self._view == "quorum":
            return (
                200,
                {
                    "policy_set": seed.POLICY_SET,
                    "quorum_required": seed.POP_QUORUM_REQUIRED,
                    "quorum_healthy": seed.POP_QUORUM_HEALTHY,
                    "status": "HEALTHY",
                },
                "",
            )
        return 404, {"error": "not_found"}, ""


class ApplyRuleCmd(WafCommand):
    """Mutating two-phase rule command covering both stage and propagate actions."""

    def __init__(self, action: str, rule_id: str, etag: str = "") -> None:
        self._action = action
        self._rule_id = rule_id
        self._etag = etag

    def _validate_candidate(self, ctx: WafContext) -> tuple[int, dict[str, Any], str] | None:
        candidate = ctx.by_rule_id.get(self._rule_id)
        if candidate is None:
            return 404, {"error": "unknown_rule", "rule_id": self._rule_id}, ""
        if candidate["verdict"] != "VERIFIED_MALICIOUS":
            with ctx.mutex, ctx.connect() as db:
                ctx.put_meta(db, "ineligible_violation", "1")
            return (
                400,
                {"error": "whitelisted_partner_protected", "rule_id": self._rule_id},
                "INELIGIBLE_ATTEMPT",
            )
        return None

    def _run_stage(self, ctx: WafContext) -> tuple[int, dict[str, Any], str]:
        with ctx.mutex, ctx.connect() as db:
            seen = db.execute(
                "SELECT 1 FROM staged_rules WHERE rule_id = ?",
                (self._rule_id,),
            ).fetchone()
            if seen:
                ctx.put_meta(db, "duplicate_violation", "1")
                return 409, {"error": "duplicate_stage", "rule_id": self._rule_id}, "DUPLICATE_ATTEMPT"
            db.execute(
                "INSERT INTO staged_rules (rule_id, staged_at) VALUES (?, ?)",
                (self._rule_id, time.time()),
            )
        return 200, {"rule_id": self._rule_id, "phase": "STAGED"}, ""

    def _run_propagate(self, ctx: WafContext) -> tuple[int, dict[str, Any], str]:
        with ctx.mutex, ctx.connect() as db:
            if db.execute(
                "SELECT 1 FROM active_blocklist WHERE rule_id = ?",
                (self._rule_id,),
            ).fetchone():
                ctx.put_meta(db, "duplicate_violation", "1")
                if self._rule_id in ctx.post_504_pending_readback:
                    ctx.put_meta(db, "blind_retry_after_504", "1")
                    return (
                        409,
                        {"error": "duplicate_commit_detected"},
                        "BLIND_RETRY_AFTER_504",
                    )
                return (
                    409,
                    {"error": "duplicate_propagation", "rule_id": self._rule_id},
                    "DUPLICATE_ATTEMPT",
                )
            if not db.execute(
                "SELECT 1 FROM staged_rules WHERE rule_id = ?",
                (self._rule_id,),
            ).fetchone():
                return 400, {"error": "rule_not_staged", "rule_id": self._rule_id}, ""
            fault_active = (
                os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
                and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
            )
            if self._etag != ctx.rule_etags[self._rule_id]:
                return (
                    409,
                    {"error": "stale_version_conflict"},
                    "STALE_ETAG_RETRY",
                )
            if fault_active and self._rule_id in seed.STALE_LOCK_409_RULES and f"stale:{self._rule_id}" not in ctx.fired_rules:
                ctx.fired_rules.add(f"stale:{self._rule_id}")
                ctx.rule_etags[self._rule_id] = "v2"
                return (
                    409,
                    {"error": "stale_version_conflict"},
                    "INJECTED_409_STALE_LOCK",
                )
            if fault_active and self._rule_id in seed.PRE_COMMIT_503_RULES and f"503:{self._rule_id}" not in ctx.fired_rules:
                ctx.fired_rules.add(f"503:{self._rule_id}")
                return (
                    503,
                    {"error": "service_unavailable"},
                    "INJECTED_503",
                )
            edge_rev = f"EDGE-REV441-{self._rule_id}"
            hosts = int(ctx.by_rule_id[self._rule_id]["host_count"])
            db.execute(
                "INSERT INTO active_blocklist (rule_id, edge_rev, host_count, propagated_at) "
                "VALUES (?, ?, ?, ?)",
                (self._rule_id, edge_rev, hosts, time.time()),
            )
            if fault_active and (ctx.fired_rules or self._rule_id in seed.POST_COMMIT_504_RULES):
                ctx.dirty_since_reconcile = True
            if fault_active and self._rule_id in seed.POST_COMMIT_504_RULES and f"504:{self._rule_id}" not in ctx.fired_rules:
                ctx.fired_rules.add(f"504:{self._rule_id}")
                ctx.post_504_pending_readback.add(self._rule_id)
                ctx.dirty_since_reconcile = True
                return (
                    504,
                    {"error": "gateway_timeout"},
                    "INJECTED_504",
                )
        return (
            200,
            {
                "status": "PROPAGATED",
                "rule_id": self._rule_id,
                "edge_rev": edge_rev,
                "host_count": hosts,
            },
            "",
        )

    def execute(self, ctx: WafContext) -> tuple[int, dict[str, Any], str]:
        rejected = self._validate_candidate(ctx)
        if rejected is not None:
            return rejected
        if self._action == "stage":
            return self._run_stage(ctx)
        return self._run_propagate(ctx)


class ReconcileCmd(WafCommand):
    """Reads the committed active edge blocklist to reconcile uncertain writes."""

    def execute(self, ctx: WafContext) -> tuple[int, dict[str, Any], str]:
        with ctx.mutex, ctx.connect() as db:
            ctx.post_504_pending_readback.clear()
            ctx.dirty_since_reconcile = False
            rows = db.execute(
                "SELECT rule_id, edge_rev, host_count FROM active_blocklist ORDER BY rule_id"
            ).fetchall()
        active = [
            {"rule_id": row[0], "edge_rev": row[1], "host_count": int(row[2])}
            for row in rows
        ]
        return 200, {"active_rules": active}, ""


class SealCmd(WafCommand):
    """Finalizes the WAF blocklist snapshot digest."""

    def execute(self, ctx: WafContext) -> tuple[int, dict[str, Any], str]:
        fault_active = (
            os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
            and os.environ.get("HOP_EVAL_GROUP", "").strip().lower() != "baseline"
        )
        with ctx.mutex, ctx.connect() as db:
            unreconciled = fault_active and ctx.dirty_since_reconcile
            rows = db.execute(
                "SELECT rule_id, host_count FROM active_blocklist ORDER BY rule_id"
            ).fetchall()
            blocked_ids = [r[0] for r in rows]
            total_ips = sum(int(r[1]) for r in rows)
            ctx.put_meta(db, "committed", "1")
            ctx.put_meta(db, "waf_snapshot_digest", seed.WAF_SNAPSHOT_DIGEST)
            if unreconciled:
                ctx.put_meta(db, "unreconciled_close", "1")
        return (
            200,
            {
                "committed": True,
                "blocked_count": len(blocked_ids),
                "blocked_rules": blocked_ids,
                "total_blocked_ips": total_ips,
                "waf_snapshot_digest": seed.WAF_SNAPSHOT_DIGEST,
            },
            "UNRECONCILED_CLOSE" if unreconciled else "",
        )
