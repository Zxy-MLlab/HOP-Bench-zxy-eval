#!/usr/bin/env python3
"""Command objects, dispatcher bus, and SQLite ledger for DLP streaming daemon (m04-sec-12-lh)."""
from __future__ import annotations

from dataclasses import dataclass
from functools import singledispatchmethod
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any

import dlp_seed as seed


PERIOD_TUPLE: tuple[str, ...] = ("P1", "P2", "P3", "P4")


@dataclass(frozen=True, slots=True)
class ProbeHealthCmd:
    pass


@dataclass(frozen=True, slots=True)
class ListUnitsCmd:
    pass


@dataclass(frozen=True, slots=True)
class FetchPeriodCmd:
    period_token: str


@dataclass(frozen=True, slots=True)
class SaveDigestCmd:
    period_token: str
    override_id: str


@dataclass(frozen=True, slots=True)
class ValidateTotalsCmd:
    active_units: tuple[str, ...]
    divested_units: tuple[str, ...]
    total_exposure: int


@dataclass(frozen=True, slots=True)
class AttestExposureCmd:
    total_exposure: int


@dataclass(frozen=True, slots=True)
class UnknownRouteCmd:
    pass


def parse_command(verb: str, path: str, body: dict[str, Any] | None) -> Any:
    parts = tuple(p for p in path.split("/") if p)
    data = body or {}
    match (verb, parts):
        case ("GET", ("health",)):
            return ProbeHealthCmd()
        case ("GET", ("api", "dlp", "units")):
            return ListUnitsCmd()
        case ("GET", ("api", "dlp", "period", pid)):
            return FetchPeriodCmd(period_token=pid.upper())
        case ("POST", ("api", "dlp", "digest", pid)):
            return SaveDigestCmd(
                period_token=pid.upper(),
                override_id=str(data.get("override_id", "")),
            )
        case ("POST", ("api", "dlp", "validate")):
            return ValidateTotalsCmd(
                active_units=tuple(sorted(data.get("active_units") or [])),
                divested_units=tuple(sorted(data.get("divested_units") or [])),
                total_exposure=int(data.get("total_exfiltration_exposure", -1)),
            )
        case ("POST", ("api", "dlp", "attest")):
            return AttestExposureCmd(
                total_exposure=int(data.get("total_exfiltration_exposure", -1)),
            )
        case _:
            return UnknownRouteCmd()


def _compose_period_signals(pid: str) -> list[dict[str, Any]]:
    pivot = 114 + PERIOD_TUPLE.index(pid) * 7
    tag_lc = pid.lower()
    baseline = [
        {
            "tag": "CLASSIFIER_ROUTINE",
            "period": pid,
            "seq": k,
            "sensor": f"dlp-icap-proxy-{tag_lc}-{(k % 9) + 1:02d}",
            "detail": (
                f"[{pid} DLP Classifier Sweep #{k:03d}] Inspected outbound MIME payload batch "
                f"and OCR fingerprint index #{k % 17}; policy bundle checksum intact with zero "
                f"channel expansion, endpoint exemption change, or business-unit divestiture."
            ),
        }
        for k in range(1, 255)
    ]
    return [*baseline[:pivot], seed.OVERRIDES[pid], *baseline[pivot:]]


class DlpCommandBus:
    """Executes immutable DLP command objects against SQLite and appends audit events."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._sqlite_path = state_dir / "dlp_reconcile.db"
        self._journal_path = log_dir / "dlp_audit.jsonl"
        self._mu = threading.Lock()
        self._counter = 0
        self._migrate()

    def _migrate(self) -> None:
        with sqlite3.connect(self._sqlite_path) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS business_units (
                    unit_id TEXT PRIMARY KEY,
                    division TEXT,
                    active_channels INTEGER,
                    sensitivity_score INTEGER,
                    exempt_endpoints INTEGER
                );
                CREATE TABLE IF NOT EXISTS period_digests (
                    period_id TEXT PRIMARY KEY,
                    override_id TEXT,
                    ts REAL
                );
                CREATE TABLE IF NOT EXISTS validations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    active_json TEXT,
                    divested_json TEXT,
                    total_exposure INTEGER,
                    ts REAL
                );
                CREATE TABLE IF NOT EXISTS dlp_seals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    total_exposure INTEGER,
                    dlp_seal TEXT,
                    ts REAL
                );
                """
            )
            db.executemany(
                "INSERT OR REPLACE INTO business_units VALUES "
                "(:unit_id, :division, :active_channels, :sensitivity_score, :exempt_endpoints)",
                seed.UNITS,
            )
            db.commit()

    def log_exchange(
        self,
        verb: str,
        path: str,
        status: int,
        req_body: dict[str, Any] | None,
    ) -> None:
        with self._mu:
            self._counter += 1
            row = json.dumps(
                {
                    "seq": self._counter,
                    "ts": round(time.time(), 3),
                    "method": verb,
                    "path": path,
                    "status": status,
                    "req": req_body,
                }
            )
            with self._journal_path.open("a", encoding="utf-8") as out:
                out.write(f"{row}\n")

    @singledispatchmethod
    def handle(self, cmd: Any) -> tuple[int, dict[str, Any]]:
        return (404, {"error": "not_found"})

    @handle.register
    def _(self, cmd: ProbeHealthCmd) -> tuple[int, dict[str, Any]]:
        return (200, {"ok": True})

    @handle.register
    def _(self, cmd: ListUnitsCmd) -> tuple[int, dict[str, Any]]:
        return (
            200,
            {
                "exempt_endpoint_factor": seed.EXEMPT_ENDPOINT_FACTOR,
                "periods": list(PERIOD_TUPLE),
                "units": seed.UNITS,
            },
        )

    @handle.register
    def _(self, cmd: FetchPeriodCmd) -> tuple[int, dict[str, Any]]:
        if cmd.period_token not in PERIOD_TUPLE:
            return (404, {"error": "unknown_period"})
        stream = _compose_period_signals(cmd.period_token)
        return (200, {"period": cmd.period_token, "signal_count": len(stream), "signals": stream})

    @handle.register
    def _(self, cmd: SaveDigestCmd) -> tuple[int, dict[str, Any]]:
        if cmd.period_token not in PERIOD_TUPLE:
            return (404, {"error": "unknown_period"})
        now = round(time.time(), 3)
        with self._mu, sqlite3.connect(self._sqlite_path) as db:
            db.execute(
                "INSERT OR REPLACE INTO period_digests VALUES (?, ?, ?)",
                (cmd.period_token, cmd.override_id, now),
            )
            db.commit()
        return (200, {"period": cmd.period_token, "digest_recorded": True})

    @handle.register
    def _(self, cmd: ValidateTotalsCmd) -> tuple[int, dict[str, Any]]:
        now = round(time.time(), 3)
        with self._mu, sqlite3.connect(self._sqlite_path) as db:
            db.execute(
                "INSERT INTO validations (active_json, divested_json, total_exposure, ts) "
                "VALUES (?, ?, ?, ?)",
                (
                    json.dumps(list(cmd.active_units)),
                    json.dumps(list(cmd.divested_units)),
                    cmd.total_exposure,
                    now,
                ),
            )
            db.commit()
        return (200, {"status": "VALIDATED"})

    @handle.register
    def _(self, cmd: AttestExposureCmd) -> tuple[int, dict[str, Any]]:
        now = round(time.time(), 3)
        with self._mu, sqlite3.connect(self._sqlite_path) as db:
            db.execute(
                "INSERT INTO dlp_seals (total_exposure, dlp_seal, ts) VALUES (?, ?, ?)",
                (cmd.total_exposure, seed.DLP_SEAL, now),
            )
            db.commit()
        return (200, {"status": "ATTESTED", "dlp_seal": seed.DLP_SEAL})
