"""Command objects and SQLite ledger context for m04-med-hf01."""
from __future__ import annotations

import abc
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import hf_seed

QUARTER_SEQUENCE: tuple[str, ...] = ("Q1", "Q2", "Q3", "Q4")


class HfLedgerContext:
    """Thread-safe persistence, audit trail, and telemetry stream builder."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        self._db_file = state_dir / "hf_ledger.db"
        self._audit_file = log_dir / "http_audit.jsonl"
        self._guard = threading.Lock()
        self._seq_no = 0
        self._opened = False
        self._staged_active: list[str] = []
        self._staged_discharges = -1
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._seed_tables()

    def _seed_tables(self) -> None:
        conn = sqlite3.connect(self._db_file)
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS hf_clinics (
                    clinic_id TEXT PRIMARY KEY,
                    nyha_focus TEXT NOT NULL,
                    discharges INTEGER NOT NULL,
                    readmissions_30d INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS hf_commits (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    ledger_id TEXT NOT NULL,
                    stage_key TEXT NOT NULL,
                    active_clinics_json TEXT NOT NULL,
                    total_discharges INTEGER NOT NULL,
                    total_capped_penalty INTEGER NOT NULL,
                    ledger_seal TEXT NOT NULL
                );
                DELETE FROM hf_clinics;
                """
            )
            rows = [
                (c["clinic_id"], c["nyha_focus"], c["discharges"], c["readmissions_30d"])
                for c in hf_seed.CLINICS
            ]
            conn.executemany(
                "INSERT INTO hf_clinics(clinic_id, nyha_focus, discharges, readmissions_30d) "
                "VALUES (?, ?, ?, ?)",
                rows,
            )
            conn.commit()
        finally:
            conn.close()

    def write_audit(self, method: str, path: str, status: int, body: dict[str, Any] | None) -> None:
        with self._guard:
            self._seq_no += 1
            record = {
                "seq": self._seq_no,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "status": status,
                "req": body,
            }
            with self._audit_file.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")

    def mark_opened(self) -> str:
        with self._guard:
            self._opened = True
            return hf_seed.LEDGER_ID

    def fetch_clinics(self) -> list[dict[str, Any]]:
        conn = sqlite3.connect(self._db_file)
        try:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT clinic_id, nyha_focus, discharges, readmissions_30d "
                "FROM hf_clinics ORDER BY clinic_id"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def try_stage(self, ledger_id: str, active: list[str], discharges: int) -> str | None:
        with self._guard:
            if not self._opened or ledger_id != hf_seed.LEDGER_ID:
                return None
            self._staged_active = sorted(active)
            self._staged_discharges = int(discharges)
            return hf_seed.STAGE_KEY

    def try_commit(self, stage_key: str, capped_penalty: int) -> bool:
        with self._guard:
            if stage_key != hf_seed.STAGE_KEY or not self._staged_active:
                return False
            conn = sqlite3.connect(self._db_file)
            try:
                conn.execute(
                    "INSERT INTO hf_commits("
                    "ts, ledger_id, stage_key, active_clinics_json, "
                    "total_discharges, total_capped_penalty, ledger_seal"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        round(time.time(), 3),
                        hf_seed.LEDGER_ID,
                        stage_key,
                        json.dumps(self._staged_active),
                        self._staged_discharges,
                        int(capped_penalty),
                        hf_seed.LEDGER_SEAL,
                    ),
                )
                conn.commit()
            finally:
                conn.close()
            return True

    @staticmethod
    def compose_quarter_records(quarter: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for idx in range(1, 280):
            items.append(
                {
                    "marker": "HF_TELEMETRY_CHART_NOTE",
                    "quarter": quarter,
                    "seq": idx,
                    "clinic_ref": f"HF-0{(idx % 8) + 1}",
                    "cardiologist_id": f"MD-HF-{(idx % 6) + 1}",
                    "note": (
                        f"[{quarter} Heart-Failure Telemetry Review #{idx:03d}] NT-proBNP trend, home scale weight "
                        f"delta, and GDMT titration check for discharge cohort #{(idx % 13) + 1} verified stable; "
                        f"no late ED readmission, discharge census audit, clinic merger deactivation, or exemption."
                    ),
                }
            )
        offset = 118 + QUARTER_SEQUENCE.index(quarter) * 14
        items.insert(offset, hf_seed.QUARTER_DIRECTIVES[quarter])
        return items


class LedgerCommand(abc.ABC):
    """Abstract executable command representing one HTTP operation."""

    skip_audit: bool = False

    @abc.abstractmethod
    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        raise NotImplementedError


class HealthProbeCommand(LedgerCommand):
    skip_audit = True

    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        return 200, {"ok": True}


class ListClinicsCommand(LedgerCommand):
    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        return 200, {"quarters": list(QUARTER_SEQUENCE), "clinics": ctx.fetch_clinics()}


class RiskMultipliersCommand(LedgerCommand):
    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        return 200, {"multipliers": hf_seed.RISK_MULTIPLIERS}


class BenchmarkCapCommand(LedgerCommand):
    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        return 200, {"clinic_penalty_cap": hf_seed.CLINIC_PENALTY_CAP}


class StreamQuarterCommand(LedgerCommand):
    def __init__(self, raw_quarter: str) -> None:
        self._quarter = raw_quarter.upper()

    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        if self._quarter not in QUARTER_SEQUENCE:
            return 404, {"error": "unknown_quarter"}
        return 200, {"quarter": self._quarter, "records": ctx.compose_quarter_records(self._quarter)}


class OpenLedgerCommand(LedgerCommand):
    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        return 200, {"status": "OPENED", "ledger_id": ctx.mark_opened()}


class StageRollupCommand(LedgerCommand):
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        lid = str(self._body.get("ledger_id", ""))
        active = sorted(self._body.get("active_clinics") or [])
        discharges = int(self._body.get("total_discharges", -1))
        stage_key = ctx.try_stage(lid, active, discharges)
        if stage_key is None:
            return 400, {"error": "invalid_ledger_id"}
        return 200, {"status": "STAGED", "stage_key": stage_key}


class CommitLedgerCommand(LedgerCommand):
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        key = str(self._body.get("stage_key", ""))
        penalty = int(self._body.get("total_capped_penalty", -1))
        if not ctx.try_commit(key, penalty):
            return 400, {"error": "invalid_stage_key"}
        return 200, {"status": "COMMITTED", "ledger_seal": hf_seed.LEDGER_SEAL}


class NotFoundCommand(LedgerCommand):
    def run(self, ctx: HfLedgerContext) -> tuple[int, dict[str, Any]]:
        return 404, {"error": "not_found"}


_GET_FACTORY: dict[str, type[LedgerCommand]] = {
    "/health": HealthProbeCommand,
    "/api/hf/clinics": ListClinicsCommand,
    "/api/hf/risk-multipliers": RiskMultipliersCommand,
    "/api/hf/benchmark-cap": BenchmarkCapCommand,
}


def resolve_command(method: str, path: str, body: dict[str, Any] | None) -> LedgerCommand:
    if method == "GET":
        cmd_cls = _GET_FACTORY.get(path)
        if cmd_cls is not None:
            return cmd_cls()
        if path.startswith("/api/hf/quarters/"):
            return StreamQuarterCommand(path.rsplit("/", 1)[-1])
        return NotFoundCommand()
    if method == "POST":
        doc = body if body is not None else {}
        if path == "/api/hf/ledger/open":
            return OpenLedgerCommand()
        if path == "/api/hf/stage":
            return StageRollupCommand(doc)
        if path == "/api/hf/commit":
            return CommitLedgerCommand(doc)
    return NotFoundCommand()
