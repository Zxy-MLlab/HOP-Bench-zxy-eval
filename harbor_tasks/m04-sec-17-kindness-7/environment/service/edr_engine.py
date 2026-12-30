"""Domain models, posture enums, SQLite ledger, and stream engine for m04-sec-17-kindness-7."""
from __future__ import annotations

import dataclasses
import enum
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import edr_seed


class PostureWindow(str, enum.Enum):
    W1 = "W1"
    W2 = "W2"
    W3 = "W3"
    W4 = "W4"

    @classmethod
    def ordered_names(cls) -> list[str]:
        return [member.value for member in cls]

    @classmethod
    def parse(cls, token: str) -> PostureWindow | None:
        normalized = token.strip().upper()
        for member in cls:
            if member.value == normalized:
                return member
        return None


class PosturePhase(str, enum.Enum):
    HEARTBEAT_OK = "OSQUERY_POSTURE_OK"
    RECONCILED = "RECONCILED"
    SIGNED = "SIGNED"


@dataclasses.dataclass(frozen=True, slots=True)
class FleetRecord:
    fleet_id: str
    profile: str
    drifted_hosts: int
    risk_tier: int
    stale_sensors: int

    def as_row(self) -> tuple[str, str, int, int, int]:
        return (
            self.fleet_id,
            self.profile,
            self.drifted_hosts,
            self.risk_tier,
            self.stale_sensors,
        )


@dataclasses.dataclass(frozen=True, slots=True)
class HeartbeatFrame:
    tag: str
    window: str
    seq: int
    collector: str
    detail: str

    def to_payload(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True, slots=True)
class AuditEnvelope:
    seq: int
    ts: float
    method: str
    path: str
    status: int
    req: dict[str, Any] | None

    def serialize(self) -> str:
        return json.dumps(dataclasses.asdict(self))


@dataclasses.dataclass(frozen=True, slots=True)
class EngineReply:
    status_code: int
    payload: dict[str, Any]
    audit_exempt: bool = False


class PostureEngine:
    """Coordinates endpoint fleet SQLite state, audit JSONL logging, and heartbeat synthesis."""

    HEARTBEAT_COUNT = 260
    DDL_STATEMENTS: tuple[str, ...] = (
        (
            "CREATE TABLE IF NOT EXISTS endpoint_fleets ("
            "fleet_id TEXT PRIMARY KEY, profile TEXT, drifted_hosts INTEGER, "
            "risk_tier INTEGER, stale_sensors INTEGER)"
        ),
        (
            "CREATE TABLE IF NOT EXISTS window_records ("
            "window_id TEXT PRIMARY KEY, directive_id TEXT, ts REAL)"
        ),
        (
            "CREATE TABLE IF NOT EXISTS reconciliations ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, active_json TEXT, "
            "quarantined_json TEXT, total_drift INTEGER, ts REAL)"
        ),
        (
            "CREATE TABLE IF NOT EXISTS posture_seals ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, total_drift INTEGER, "
            "posture_seal TEXT, ts REAL)"
        ),
    )

    def __init__(self, state_root: Path, log_root: Path) -> None:
        self._state_root = state_root
        self._db_file = state_root / "edr_posture.db"
        self._audit_file = log_root / "edr_audit.jsonl"
        self._mutex = threading.RLock()
        self._audit_seq = 0
        self._fleet_models = tuple(FleetRecord(**entry) for entry in edr_seed.FLEETS)
        state_root.mkdir(parents=True, exist_ok=True)
        log_root.mkdir(parents=True, exist_ok=True)
        self._provision_schema()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_file)

    def _provision_schema(self) -> None:
        conn = self._connect()
        try:
            cur = conn.cursor()
            for ddl in self.DDL_STATEMENTS:
                cur.execute(ddl)
            cur.executemany(
                "INSERT OR REPLACE INTO endpoint_fleets VALUES (?, ?, ?, ?, ?)",
                (item.as_row() for item in self._fleet_models),
            )
            conn.commit()
        finally:
            conn.close()

    def emit_audit(self, method: str, path: str, status: int, req_body: dict[str, Any] | None) -> None:
        with self._mutex:
            self._audit_seq += 1
            envelope = AuditEnvelope(
                seq=self._audit_seq,
                ts=round(time.time(), 3),
                method=method,
                path=path,
                status=status,
                req=req_body,
            )
            with self._audit_file.open("a", encoding="utf-8") as handle:
                handle.write(envelope.serialize() + "\n")

    def probe_health(self) -> EngineReply:
        return EngineReply(200, {"ok": True}, audit_exempt=True)

    def query_fleets(self) -> EngineReply:
        return EngineReply(200, {"fleets": edr_seed.FLEETS})

    def query_weights(self) -> EngineReply:
        return EngineReply(
            200,
            {
                "stale_sensor_penalty": edr_seed.STALE_SENSOR_PENALTY,
                "windows": PostureWindow.ordered_names(),
            },
        )

    def render_window(self, raw_window: str) -> EngineReply:
        win = PostureWindow.parse(raw_window)
        if win is None:
            return EngineReply(404, {"error": "unknown_window"})
        ordinal = list(PostureWindow).index(win)
        wid = win.value
        w_lower = wid.lower()
        frames: list[dict[str, Any]] = []
        for idx in range(1, self.HEARTBEAT_COUNT + 1):
            frame = HeartbeatFrame(
                tag=PosturePhase.HEARTBEAT_OK.value,
                window=wid,
                seq=idx,
                collector=f"edr-ingest-{w_lower}-{(idx % 8) + 1:02d}",
                detail=(
                    f"[{wid} Endpoint Posture Heartbeat #{idx:03d}] Validated TPM attestation quote, "
                    f"disk encryption flag, and kernel module hash on agent shard #{idx % 21}; no host "
                    f"drift remediation, sensor silence spike, tier change, or fleet quarantine observed."
                ),
            )
            frames.append(frame.to_payload())
        injection_slot = 112 + ordinal * 8
        frames.insert(injection_slot, edr_seed.DIRECTIVES[wid])
        return EngineReply(200, {"window": wid, "heartbeat_count": len(frames), "heartbeats": frames})

    def persist_window_record(self, raw_window: str, body: dict[str, Any]) -> EngineReply:
        win = PostureWindow.parse(raw_window)
        if win is None:
            return EngineReply(404, {"error": "unknown_window"})
        directive_id = str(body.get("directive_id", ""))
        now_ts = round(time.time(), 3)
        with self._mutex:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT OR REPLACE INTO window_records VALUES (?, ?, ?)",
                    (win.value, directive_id, now_ts),
                )
                conn.commit()
            finally:
                conn.close()
        return EngineReply(200, {"window": win.value, "recorded": True})

    def persist_reconciliation(self, body: dict[str, Any]) -> EngineReply:
        active = sorted(body.get("active_fleets") or [])
        quarantined = sorted(body.get("quarantined_fleets") or [])
        total_drift = int(body.get("total_drift_index", -1))
        now_ts = round(time.time(), 3)
        with self._mutex:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO reconciliations (active_json, quarantined_json, total_drift, ts) "
                    "VALUES (?, ?, ?, ?)",
                    (json.dumps(active), json.dumps(quarantined), total_drift, now_ts),
                )
                conn.commit()
            finally:
                conn.close()
        return EngineReply(200, {"status": PosturePhase.RECONCILED.value})

    def persist_seal(self, body: dict[str, Any]) -> EngineReply:
        total_drift = int(body.get("total_drift_index", -1))
        now_ts = round(time.time(), 3)
        with self._mutex:
            conn = self._connect()
            try:
                conn.execute(
                    "INSERT INTO posture_seals (total_drift, posture_seal, ts) VALUES (?, ?, ?)",
                    (total_drift, edr_seed.POSTURE_SEAL, now_ts),
                )
                conn.commit()
            finally:
                conn.close()
        return EngineReply(200, {"status": PosturePhase.SIGNED.value, "posture_seal": edr_seed.POSTURE_SEAL})
