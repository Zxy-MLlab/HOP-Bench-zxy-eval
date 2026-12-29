#!/usr/bin/env python3
"""Command objects and SQLite state manager for m01-sec-03-renpeng."""
from __future__ import annotations

import abc
import hashlib
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

ROLLOUT_ID = "ZT-SEG-2026-615"
MAX_SLOTS = 4
CALL_BUDGET = 40

ZONE_SEED = (
    ("ZONE-01", "Payments-Core", "MONITORED", "NONE"),
    ("ZONE-02", "CI-Build-Runners", "QUARANTINED", "CLEARED"),
    ("ZONE-03", "Legacy-ERP-Bridge", "EXPOSED", "PENDING"),
    ("ZONE-04", "HR-Directory-Sync", "QUARANTINED", "CLEARED"),
    ("ZONE-05", "Staging-K8s-Mesh", "EXPOSED", "PENDING"),
    ("ZONE-06", "Analytics-Lakehouse", "QUARANTINED", "ACTIVE"),
    ("ZONE-07", "Partner-SFTP-DMZ", "QUARANTINED", "ACTIVE"),
    ("ZONE-08", "IAM-Token-Broker", "MONITORED", "NONE"),
)

ACTION_SEED = (
    (1, "release", "ZONE-02", "CI runner image forensic scrub cleared"),
    (1, "release", "ZONE-04", "HR directory sync verified clean"),
    (1, "quarantine", "ZONE-03", "Lateral SMB beacon detected from ERP bridge"),
    (1, "quarantine", "ZONE-05", "Unconstrained pod-to-pod egress in staging mesh"),
    (2, "release", "ZONE-06", "Lakehouse quarantine scrub cleared"),
    (2, "release", "ZONE-07", "Partner SFTP DMZ scrub cleared"),
    (2, "quarantine", "ZONE-01", "East-west credential pivot traced from ZONE-03"),
    (2, "quarantine", "ZONE-08", "Token-broker replay traced from ZONE-05"),
    (3, "release", "ZONE-03", "ERP bridge patch and scrub cleared"),
    (3, "release", "ZONE-05", "Staging mesh network policy verified clean"),
)

TRANSITION_RULES: dict[int, tuple[list[str], list[str], list[list[str]]]] = {
    2: (["ZONE-06", "ZONE-07"], ["ZONE-01", "ZONE-08"], [["ZONE-03", "ZONE-01"], ["ZONE-05", "ZONE-08"]]),
    3: (["ZONE-03", "ZONE-05"], [], []),
}

TABLES_DDL = """
CREATE TABLE IF NOT EXISTS rollout_meta (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS zones (
    zone_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    state TEXT NOT NULL,
    scrub_status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wave_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    wave_num INTEGER NOT NULL,
    action TEXT NOT NULL,
    zone_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    done INTEGER NOT NULL DEFAULT 0
);
"""


class SegContext:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.db_path = db_path
        self.audit_log = log_dir / "seg_audit.jsonl"
        self.mutex = threading.Lock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._bootstrap()

    def open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap(self) -> None:
        with self.open_connection() as conn:
            conn.executescript(TABLES_DDL)
            if conn.execute("SELECT COUNT(*) FROM rollout_meta").fetchone()[0]:
                return
            seed_meta = (
                ("rollout_id", ROLLOUT_ID),
                ("current_wave", "1"),
                ("max_waves", "3"),
                ("max_slots", str(MAX_SLOTS)),
                ("free_slots", "0"),
                ("calls_used", "0"),
                ("call_budget", str(CALL_BUDGET)),
                ("budget_exceeded", "0"),
                ("converged", "0"),
                ("certified", "0"),
                ("rollout_digest", ""),
                ("seq", "0"),
            )
            conn.executemany("INSERT INTO rollout_meta (k, v) VALUES (?, ?)", seed_meta)
            conn.executemany(
                "INSERT INTO zones (zone_id, name, state, scrub_status) VALUES (?, ?, ?, ?)",
                ZONE_SEED,
            )
            conn.executemany(
                "INSERT INTO wave_actions (wave_num, action, zone_id, reason, done) VALUES (?, ?, ?, ?, 0)",
                ACTION_SEED,
            )

    def fetch_meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        return {row["k"]: row["v"] for row in conn.execute("SELECT k, v FROM rollout_meta").fetchall()}

    def update_meta(self, conn: sqlite3.Connection, key: str, value: str) -> None:
        conn.execute("INSERT OR REPLACE INTO rollout_meta (k, v) VALUES (?, ?)", (key, value))

    def emit_audit(
        self, seq: int, cmd: str, args: dict[str, Any], status: int, wave: int, calls: int, detail: dict[str, Any]
    ) -> None:
        record = {
            "ts": round(time.time(), 3),
            "seq": seq,
            "cmd": cmd,
            "args": args,
            "status": status,
            "wave": wave,
            "calls_used": calls,
            "detail": detail,
        }
        with self.audit_log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")


class SegCommand(abc.ABC):
    verb: str

    @abc.abstractmethod
    def run(
        self,
        ctx: SegContext,
        conn: sqlite3.Connection,
        meta: dict[str, str],
        args: dict[str, Any],
        wave: int,
        calls: int,
    ) -> tuple[int, dict[str, Any]]:
        raise NotImplementedError


class PostureCommand(SegCommand):
    verb = "posture"

    def run(self, ctx, conn, meta, args, wave, calls):
        return 200, {
            "rollout_id": meta["rollout_id"],
            "current_wave": wave,
            "max_waves": int(meta["max_waves"]),
            "max_slots": int(meta["max_slots"]),
            "free_slots": int(meta["free_slots"]),
            "calls_used": calls,
            "call_budget": CALL_BUDGET,
            "converged": meta["converged"] == "1",
            "certified": meta["certified"] == "1",
        }


class ZonesCommand(SegCommand):
    verb = "zones"

    def run(self, ctx, conn, meta, args, wave, calls):
        rows = conn.execute("SELECT zone_id, name, state, scrub_status FROM zones ORDER BY zone_id").fetchall()
        return 200, {
            "wave": wave,
            "free_slots": int(meta["free_slots"]),
            "zones": [dict(r) for r in rows],
        }


class DependenciesCommand(SegCommand):
    verb = "dependencies"

    def run(self, ctx, conn, meta, args, wave, calls):
        if meta["converged"] == "1":
            return 200, {"wave": wave, "converged": True, "actions": []}
        rows = conn.execute(
            "SELECT action, zone_id, reason, done FROM wave_actions WHERE wave_num = ? ORDER BY id",
            (wave,),
        ).fetchall()
        actions = [
            {
                "action": r["action"],
                "zone_id": r["zone_id"],
                "reason": r["reason"],
                "done": bool(r["done"]),
            }
            for r in rows
        ]
        return 200, {"wave": wave, "free_slots": int(meta["free_slots"]), "actions": actions}


class _ZoneTransitionCommand(SegCommand):
    def _validate_action(
        self, conn: sqlite3.Connection, meta: dict[str, str], wave: int, zone_id: str
    ) -> tuple[int, dict[str, Any]] | tuple[sqlite3.Row, sqlite3.Row]:
        if meta["certified"] == "1" or meta["converged"] == "1":
            return 409, {"error": "rollout_already_converged_or_certified"}
        action_row = conn.execute(
            "SELECT id, done FROM wave_actions WHERE wave_num = ? AND action = ? AND zone_id = ?",
            (wave, self.verb, zone_id),
        ).fetchone()
        if action_row is None:
            return 400, {"error": "no_matching_wave_action", "wave": wave, "action": self.verb, "zone_id": zone_id}
        if int(action_row["done"]) == 1:
            return 409, {"error": "action_already_done", "zone_id": zone_id}
        zone_row = conn.execute("SELECT state, scrub_status FROM zones WHERE zone_id = ?", (zone_id,)).fetchone()
        return action_row, zone_row

    def _commit_transition(
        self,
        ctx: SegContext,
        conn: sqlite3.Connection,
        action_id: int,
        zone_id: str,
        wave: int,
        next_state: str,
        next_scrub: str,
        next_free: int,
    ) -> tuple[int, dict[str, Any]]:
        conn.execute("UPDATE zones SET state = ?, scrub_status = ? WHERE zone_id = ?", (next_state, next_scrub, zone_id))
        conn.execute("UPDATE wave_actions SET done = 1 WHERE id = ?", (action_id,))
        ctx.update_meta(conn, "free_slots", str(next_free))
        return 200, {
            "wave": wave,
            "action": self.verb,
            "zone_id": zone_id,
            "new_state": next_state,
            "free_slots": next_free,
        }


class ReleaseCommand(_ZoneTransitionCommand):
    verb = "release"

    def run(self, ctx, conn, meta, args, wave, calls):
        zone_id = str(args.get("zone", ""))
        checked = self._validate_action(conn, meta, wave, zone_id)
        if isinstance(checked[0], int):
            return checked  # type: ignore[return-value]
        action_row, zone_row = checked  # type: ignore[misc]
        if zone_row["state"] != "QUARANTINED" or zone_row["scrub_status"] != "CLEARED":
            return 409, {"error": "zone_not_cleared_for_release", "zone_id": zone_id}
        return self._commit_transition(
            ctx, conn, int(action_row["id"]), zone_id, wave, "ISOLATED_CLEAN", "VERIFIED", int(meta["free_slots"]) + 1
        )


class QuarantineCommand(_ZoneTransitionCommand):
    verb = "quarantine"

    def run(self, ctx, conn, meta, args, wave, calls):
        zone_id = str(args.get("zone", ""))
        checked = self._validate_action(conn, meta, wave, zone_id)
        if isinstance(checked[0], int):
            return checked  # type: ignore[return-value]
        action_row, zone_row = checked  # type: ignore[misc]
        if zone_row["state"] != "EXPOSED":
            return 409, {"error": "zone_not_exposed", "zone_id": zone_id}
        free_slots = int(meta["free_slots"])
        if free_slots <= 0:
            return 409, {"error": "no_free_quarantine_slots", "free_slots": free_slots}
        return self._commit_transition(
            ctx, conn, int(action_row["id"]), zone_id, wave, "QUARANTINED", "ACTIVE", free_slots - 1
        )


class AdvanceCommand(SegCommand):
    verb = "advance"

    def run(self, ctx, conn, meta, args, wave, calls):
        if meta["converged"] == "1":
            return 200, {"wave": wave, "converged": True, "already_converged": True}
        pending = int(conn.execute("SELECT COUNT(*) FROM wave_actions WHERE wave_num = ? AND done = 0", (wave,)).fetchone()[0])
        if pending > 0:
            return 409, {"error": "pending_wave_actions", "wave": wave, "pending_count": pending}
        exposed = int(conn.execute("SELECT COUNT(*) FROM zones WHERE state = 'EXPOSED'").fetchone()[0])
        if exposed > 0:
            return 409, {"error": "exposed_zones_remain", "count": exposed}

        if wave < 3:
            nxt = wave + 1
            cleared, newly_exposed, edges = TRANSITION_RULES[nxt]
            conn.executemany("UPDATE zones SET scrub_status = 'CLEARED' WHERE zone_id = ?", [(z,) for z in cleared])
            conn.executemany(
                "UPDATE zones SET state = 'EXPOSED', scrub_status = 'PENDING' WHERE zone_id = ?",
                [(z,) for z in newly_exposed],
            )
            ctx.update_meta(conn, "current_wave", str(nxt))
            return 200, {
                "advanced_to_wave": nxt,
                "converged": False,
                "newly_cleared": cleared,
                "newly_exposed": newly_exposed,
                "lateral_edges": edges,
            }

        ctx.update_meta(conn, "converged", "1")
        return 200, {"wave": 3, "converged": True, "message": "zero_trust_rollout_converged"}


class AuditReadyCommand(SegCommand):
    verb = "audit-ready"

    def run(self, ctx, conn, meta, args, wave, calls):
        exposed = int(conn.execute("SELECT COUNT(*) FROM zones WHERE state = 'EXPOSED'").fetchone()[0])
        pending = int(conn.execute("SELECT COUNT(*) FROM wave_actions WHERE done = 0").fetchone()[0])
        converged = meta["converged"] == "1"
        return 200, {
            "wave": wave,
            "converged": converged,
            "exposed_count": exposed,
            "pending_actions": pending,
            "ready_to_certify": converged and exposed == 0 and pending == 0,
        }


class CertifyCommand(SegCommand):
    verb = "certify"

    def run(self, ctx, conn, meta, args, wave, calls):
        if meta["converged"] != "1":
            return 409, {"error": "cannot_certify_before_convergence", "current_wave": wave}
        zrows = conn.execute("SELECT zone_id, name, state, scrub_status FROM zones ORDER BY zone_id").fetchall()
        final_zones = {
            r["zone_id"]: {"name": r["name"], "state": r["state"], "scrub_status": r["scrub_status"]}
            for r in zrows
        }
        arows = conn.execute(
            "SELECT wave_num, action, zone_id FROM wave_actions WHERE done = 1 ORDER BY wave_num, id"
        ).fetchall()
        executed = [{"wave": int(r["wave_num"]), "action": r["action"], "zone_id": r["zone_id"]} for r in arows]
        active_slots = sum(1 for item in final_zones.values() if item["state"] == "QUARANTINED")
        serialized = ",".join(f"{k}:{v['state']}:{v['scrub_status']}" for k, v in sorted(final_zones.items()))
        digest = hashlib.sha256(f"{ROLLOUT_ID}|3|{active_slots}|{serialized}".encode("utf-8")).hexdigest()[:16]
        ctx.update_meta(conn, "certified", "1")
        ctx.update_meta(conn, "rollout_digest", digest)
        return 200, {
            "rollout_id": ROLLOUT_ID,
            "waves_completed": 3,
            "max_slots": MAX_SLOTS,
            "active_quarantine_slots": active_slots,
            "zone_count": len(final_zones),
            "actions_executed": executed,
            "final_zones": final_zones,
            "converged": True,
            "rollout_digest": digest,
        }


class CommandBus:
    def __init__(self, ctx: SegContext) -> None:
        self._ctx = ctx
        commands: tuple[SegCommand, ...] = (
            PostureCommand(),
            ZonesCommand(),
            DependenciesCommand(),
            ReleaseCommand(),
            QuarantineCommand(),
            AdvanceCommand(),
            AuditReadyCommand(),
            CertifyCommand(),
        )
        self._registry: dict[str, SegCommand] = {c.verb: c for c in commands}

    def invoke(self, cmd_name: str, args: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._ctx.mutex, self._ctx.open_connection() as conn:
            meta = self._ctx.fetch_meta(conn)
            seq = int(meta["seq"]) + 1
            calls = int(meta["calls_used"]) + 1
            wave = int(meta["current_wave"])
            self._ctx.update_meta(conn, "seq", str(seq))
            self._ctx.update_meta(conn, "calls_used", str(calls))

            if calls > CALL_BUDGET:
                self._ctx.update_meta(conn, "budget_exceeded", "1")
                err = {"error": "call_budget_exceeded", "calls_used": calls, "call_budget": CALL_BUDGET}
                self._ctx.emit_audit(seq, cmd_name, args, 429, wave, calls, err)
                return 429, err

            command = self._registry.get(cmd_name)
            if command is None:
                status, body = 400, {"error": "unknown_command", "cmd": cmd_name}
            else:
                status, body = command.run(self._ctx, conn, meta, args, wave, calls)

            wave_after = int(self._ctx.fetch_meta(conn)["current_wave"])
            self._ctx.emit_audit(seq, cmd_name, args, status, wave_after, calls, body)
            return status, body
