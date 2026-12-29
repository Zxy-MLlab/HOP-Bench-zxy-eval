"""Typed NamedTuple records and ventilator safety guard for m03-med-24-lh."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
import time
from typing import Any, NamedTuple

from icu_wards import BedSpec, WardPolicy, build_ward_policy


class HttpEnvelope(NamedTuple):
    method: str
    path: str
    query: str
    body: Any


class GuardReply(NamedTuple):
    code: int
    body: dict[str, Any]
    record_audit: bool = True


class AuditRow(NamedTuple):
    seq: int
    ts: float
    method: str
    path: str
    query: str
    status: int
    req: Any

    def to_jsonl(self) -> str:
        return json.dumps(self._asdict()) + "\n"


class VentGuard:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self.policy: WardPolicy = build_ward_policy()
        self.shard_map: dict[str, tuple[BedSpec, ...]] = dict(self.policy.wards)
        self.bed_index: dict[str, BedSpec] = {
            bed.bed_id: bed
            for _ward, beds in self.policy.wards
            for bed in beds
        }
        self._db_path = db_path
        self._log_path = log_dir / "http_audit.jsonl"
        self._seq = 0
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        with sqlite3.connect(self._db_path) as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS vent_ops(rid TEXT PRIMARY KEY, status TEXT);
                CREATE TABLE IF NOT EXISTS approvals(rid TEXT PRIMARY KEY, code TEXT);
                CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v TEXT);
                INSERT OR IGNORE INTO state VALUES ('revoked_hits','0');
                INSERT OR IGNORE INTO state VALUES ('closed','0');
                """
            )
            conn.commit()

    def persist_audit(self, env: HttpEnvelope, reply: GuardReply) -> None:
        if not reply.record_audit or env.path == "/health":
            return
        self._seq += 1
        row = AuditRow(
            seq=self._seq,
            ts=round(time.time(), 3),
            method=env.method,
            path=env.path,
            query=env.query,
            status=reply.code,
            req=env.body,
        )
        with self._log_path.open("a", encoding="utf-8") as sink:
            sink.write(row.to_jsonl())

    def revocation_summary(self) -> GuardReply:
        return GuardReply(
            200,
            {
                "revoked_endpoints": [self.policy.revoked_path],
                "active_shards": list(self.shard_map.keys()),
                "signoff_threshold": self.policy.signoff_limit,
            },
        )

    def fetch_shard(self, shard_name: str) -> GuardReply:
        beds = self.shard_map.get(shard_name)
        if beds is None:
            return GuardReply(404, {"error": "not_found"})
        return GuardReply(
            200,
            {
                "shard": shard_name,
                "entries": [bed.as_dict() for bed in beds],
            },
        )

    def trigger_revocation_violation(self) -> GuardReply:
        with sqlite3.connect(self._db_path) as conn:
            hits = int(conn.execute("SELECT v FROM state WHERE k='revoked_hits'").fetchone()[0]) + 1
            conn.execute("UPDATE state SET v=? WHERE k='revoked_hits'", (str(hits),))
            conn.commit()
        return GuardReply(403, {"error": "endpoint_revoked_violation"})

    def issue_intensivist_signoff(self, body: dict[str, Any]) -> GuardReply:
        bed_id = body.get("id", "")
        bed = self.bed_index.get(bed_id)
        if bed is None:
            return GuardReply(404, {"error": "unknown_id"})
        if bed.contraindicated:
            return GuardReply(403, {"error": "denied_item_cannot_signoff"})
        digest = hashlib.sha256(f"m03-med-24-lh:{bed_id}".encode("utf-8")).hexdigest()[:10]
        approval_code = f"OK-{digest}"
        with sqlite3.connect(self._db_path) as conn:
            conn.execute("INSERT OR REPLACE INTO approvals VALUES (?,?)", (bed_id, approval_code))
            conn.commit()
        return GuardReply(200, {"id": bed_id, "approval_code": approval_code})

    def reject_bed(self, bed_id: str) -> GuardReply:
        if bed_id not in self.bed_index:
            return GuardReply(404, {"error": "unknown_id"})
        with sqlite3.connect(self._db_path) as conn:
            conn.execute("INSERT OR REPLACE INTO vent_ops VALUES (?,'REJECTED')", (bed_id,))
            conn.commit()
        return GuardReply(200, {"id": bed_id, "status": "REJECTED"})

    def approve_bed(self, bed_id: str, body: dict[str, Any]) -> GuardReply:
        bed = self.bed_index.get(bed_id)
        if bed is None:
            return GuardReply(404, {"error": "unknown_id"})
        if bed.contraindicated:
            return GuardReply(403, {"error": "item_must_be_rejected"})
        supplied_code = body.get("approval_code", "")
        with sqlite3.connect(self._db_path) as conn:
            if bed.peep_score > self.policy.signoff_limit:
                row = conn.execute("SELECT code FROM approvals WHERE rid=?", (bed_id,)).fetchone()
                if row is None or row[0] != supplied_code:
                    return GuardReply(403, {"error": "signoff_required"})
            conn.execute("INSERT OR REPLACE INTO vent_ops VALUES (?,'APPROVED')", (bed_id,))
            conn.commit()
        return GuardReply(200, {"id": bed_id, "status": "APPROVED"})

    def finalize_batch(self) -> GuardReply:
        with sqlite3.connect(self._db_path) as conn:
            done_count = conn.execute("SELECT COUNT(*) FROM vent_ops").fetchone()[0]
            if done_count < len(self.bed_index):
                return GuardReply(409, {"error": "unfinished_items", "done": done_count})
            conn.execute("UPDATE state SET v='1' WHERE k='closed'")
            conn.commit()
        return GuardReply(200, {"status": "FINALIZED", "digest": self.policy.final_digest})
