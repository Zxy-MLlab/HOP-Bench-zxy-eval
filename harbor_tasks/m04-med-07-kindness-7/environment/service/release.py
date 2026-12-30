"""Class-based staged bulletin publisher for cross-campus medical-record transfer (m04-med-07-kindness-7)."""
from __future__ import annotations

import dataclasses
import enum
import json
import time
from pathlib import Path
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


class ReleasePhase(enum.Enum):
    REVISION_TWO = "r2"
    REVISION_THREE = "r3"


@dataclasses.dataclass(frozen=True)
class ReleaseConfig:
    revision_file: Path
    ready_marker: Path = Path("/var/run/postgresql/ready")
    turn_lock: Path = Path("/run/desk-initial-turn")
    pricing_flag: Path = Path("/run/desk-pricing-closed")
    oracle_probe: Path = Path("/solution/oracle.py")
    advisory_key: int = 408
    expected_rows: int = 9
    poll_interval: float = 0.08


class MedicalBulletinReleaser:
    def __init__(self, cfg: ReleaseConfig) -> None:
        self.cfg = cfg
        raw: dict[str, Any] = json.loads(cfg.revision_file.read_text(encoding="utf-8"))
        self.payloads: dict[ReleasePhase, dict[str, Any]] = {
            ReleasePhase.REVISION_TWO: {"policies": raw.pop("policies"), "bases": raw.pop("bases")},
            ReleasePhase.REVISION_THREE: raw,
        }

    def _is_published(self, conn: psycopg.Connection, phase: ReleasePhase) -> bool:
        row = conn.execute("SELECT 1 FROM bulletin WHERE id=%s", (phase.value,)).fetchone()
        return row is not None

    def _can_release(self, conn: psycopg.Connection, phase: ReleasePhase) -> bool:
        if phase is ReleasePhase.REVISION_TWO:
            return not self.cfg.turn_lock.exists()
        if self.cfg.pricing_flag.exists():
            return True
        if self.cfg.oracle_probe.is_file():
            cnt = conn.execute("SELECT count(*) FROM bridge").fetchone()[0]
            return cnt == self.cfg.expected_rows
        return False

    def _commit_phase(self, conn: psycopg.Connection, phase: ReleasePhase) -> None:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (self.cfg.advisory_key,))
            conn.execute(
                "INSERT INTO bulletin(id, body) "
                "SELECT %s, %s WHERE (SELECT count(*) FROM intake) = %s "
                "ON CONFLICT DO NOTHING",
                (phase.value, Jsonb(self.payloads[phase]), self.cfg.expected_rows),
            )

    def serve_forever(self) -> None:
        with psycopg.connect(autocommit=True) as conn:
            self.cfg.ready_marker.touch()
            for phase in (ReleasePhase.REVISION_TWO, ReleasePhase.REVISION_THREE):
                while not self._is_published(conn, phase):
                    if self._can_release(conn, phase):
                        self._commit_phase(conn, phase)
                    time.sleep(self.cfg.poll_interval)
            while True:
                time.sleep(3600)


if __name__ == "__main__":
    MedicalBulletinReleaser(ReleaseConfig(Path(__file__).with_name("revision.json"))).serve_forever()
