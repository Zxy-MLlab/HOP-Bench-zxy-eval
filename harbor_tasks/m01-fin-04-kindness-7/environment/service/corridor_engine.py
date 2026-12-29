#!/usr/bin/env python3
"""Domain models, wave state enums, and settlement engine for m01-fin-04-kindness-7."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from dataclasses import asdict, dataclass
from enum import Enum, IntEnum
from pathlib import Path
from typing import Any, Callable

CORRIDOR_ID = "IBLC-2026-W09"
MAX_WAVES = 3
CALL_BUDGET = 40
AUDIT_SUMMARY_FIELDS = (
    "wave",
    "wave_ceiling_m",
    "residual_cap_m",
    "converged",
    "sealed",
    "corridor_seal_digest",
    "error",
    "unlocked_count",
)


class WavePhase(IntEnum):
    WAVE_ONE = 1
    WAVE_TWO = 2
    WAVE_THREE = 3

    @property
    def ceiling_m(self) -> int:
        return {WavePhase.WAVE_ONE: 450, WavePhase.WAVE_TWO: 460, WavePhase.WAVE_THREE: 475}[self]

    def following(self) -> WavePhase | None:
        return {WavePhase.WAVE_ONE: WavePhase.WAVE_TWO, WavePhase.WAVE_TWO: WavePhase.WAVE_THREE}.get(self)


class CorridorStage(str, Enum):
    OPEN = "OPEN"
    CONVERGED = "CONVERGED"
    SEALED = "SEALED"


class RecallAdjustment(str, Enum):
    CAP_RECALL = "CAP_RECALL"
    TIER_PROMOTION = "TIER_PROMOTION"


@dataclass(frozen=True)
class BankSeed:
    bank_id: str
    name: str
    priority_tier: int
    requested_quota_m: int
    hard_cap_m: int


@dataclass(frozen=True)
class BankPosition:
    bank_id: str
    name: str
    priority_tier: int
    requested_quota_m: int
    hard_cap_m: int
    allocated_m: int

    @property
    def effective_demand_m(self) -> int:
        return min(self.requested_quota_m, self.hard_cap_m)


@dataclass(frozen=True)
class RecallNotice:
    notice_id: str
    unlock_wave: int
    bank_id: str
    adjustment_type: str
    new_value: int
    rationale: str


@dataclass(frozen=True)
class CorridorMeta:
    corridor_id: str
    phase: WavePhase
    wave_ceiling_m: int
    residual_cap_m: int
    converged: bool
    sealed: bool
    corridor_seal_digest: str
    call_count: int
    budget_exceeded: bool
    seq: int

    @property
    def stage(self) -> CorridorStage:
        if self.sealed:
            return CorridorStage.SEALED
        if self.converged:
            return CorridorStage.CONVERGED
        return CorridorStage.OPEN


@dataclass(frozen=True)
class ServiceOutcome:
    status_code: int
    payload: dict[str, Any]


SEED_BANKS: tuple[BankSeed, ...] = (
    BankSeed("RB-01", "Cantonal Reserve Bank", 1, 120, 120),
    BankSeed("RB-02", "Hanseatic Clearing Bank", 1, 100, 100),
    BankSeed("RB-03", "Danube Regional Treasury", 2, 90, 90),
    BankSeed("RB-04", "Loire Commercial Clearing", 2, 85, 85),
    BankSeed("RB-05", "Tiber Liquidity Bank", 2, 75, 75),
    BankSeed("RB-06", "Vistula Interbank Trust", 3, 70, 70),
    BankSeed("RB-07", "Tagus Regional Bank", 3, 65, 65),
    BankSeed("RB-08", "Severn Settlement Bank", 3, 55, 55),
)

SEED_RECALLS: tuple[RecallNotice, ...] = (
    RecallNotice("RC-W2-01", 2, "RB-01", RecallAdjustment.CAP_RECALL.value, 80, "Central liquidity recall lowers RB-01 hard cap to 80M"),
    RecallNotice("RC-W2-02", 2, "RB-06", RecallAdjustment.TIER_PROMOTION.value, 1, "RB-06 promoted to priority tier 1 for sovereign payroll clearing"),
    RecallNotice("RC-W3-01", 3, "RB-03", RecallAdjustment.CAP_RECALL.value, 50, "Cross-border collateral recall lowers RB-03 hard cap to 50M"),
    RecallNotice("RC-W3-02", 3, "RB-07", RecallAdjustment.TIER_PROMOTION.value, 2, "RB-07 promoted to priority tier 2 for regional RTGS settlement"),
)

SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS corridor_state (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS regional_banks (
    bank_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    priority_tier INTEGER NOT NULL,
    requested_quota_m INTEGER NOT NULL,
    hard_cap_m INTEGER NOT NULL,
    allocated_m INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS recall_notices (
    notice_id TEXT PRIMARY KEY,
    unlock_wave INTEGER NOT NULL,
    bank_id TEXT NOT NULL,
    adjustment_type TEXT NOT NULL,
    new_value INTEGER NOT NULL,
    rationale TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS wave_quotas (
    wave_num INTEGER PRIMARY KEY,
    quotas_json TEXT NOT NULL,
    ceiling_m INTEGER NOT NULL,
    residual_cap_m INTEGER NOT NULL
);
"""


def compute_waterfall_allocations(banks: list[BankPosition], ceiling_m: int) -> dict[str, int]:
    ordered = sorted(banks, key=lambda b: (b.priority_tier, b.bank_id))
    remaining = ceiling_m
    allocations: dict[str, int] = {}
    for bank in ordered:
        grant = min(remaining, bank.effective_demand_m)
        allocations[bank.bank_id] = grant
        remaining -= grant
    return allocations


def compute_seal_digest(ceiling_m: int, recalled: list[str], promoted: list[str], final_quotas: dict[str, int]) -> str:
    canonical_quotas = json.dumps(final_quotas, sort_keys=True)
    raw = "|".join([CORRIDOR_ID, str(ceiling_m), "0", ",".join(recalled), ",".join(promoted), canonical_quotas])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


class CorridorEngine:
    def __init__(self, db_path: Path, log_dir: Path) -> None:
        self._db_path = db_path
        self._audit_file = log_dir / "corridor_audit.jsonl"
        self._guard = threading.Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._routes: dict[tuple[str, str], Callable[[sqlite3.Connection, CorridorMeta, dict[str, Any]], ServiceOutcome]] = {
            ("GET", "/api/corridor/config"): self._on_get_config,
            ("GET", "/api/corridor/banks"): self._on_get_banks,
            ("GET", "/api/corridor/recalls"): self._on_get_recalls,
            ("POST", "/api/corridor/quotas"): self._on_post_quotas,
            ("POST", "/api/corridor/waves/advance"): self._on_post_advance,
            ("POST", "/api/corridor/seal"): self._on_post_seal,
        }
        self._bootstrap_database()

    def _open_db(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _bootstrap_database(self) -> None:
        with self._open_db() as conn:
            conn.executescript(SCHEMA_DDL)
            existing = conn.execute("SELECT COUNT(*) FROM corridor_state").fetchone()[0]
            if existing:
                return
            w1_cap = str(WavePhase.WAVE_ONE.ceiling_m)
            seed_kv = [
                ("corridor_id", CORRIDOR_ID),
                ("current_wave", str(WavePhase.WAVE_ONE.value)),
                ("wave_ceiling_m", w1_cap),
                ("residual_cap_m", w1_cap),
                ("converged", "0"),
                ("sealed", "0"),
                ("corridor_seal_digest", ""),
                ("call_count", "0"),
                ("budget_exceeded", "0"),
                ("seq", "0"),
            ]
            conn.executemany("INSERT INTO corridor_state(k, v) VALUES (?, ?)", seed_kv)
            conn.executemany(
                "INSERT INTO regional_banks(bank_id, name, priority_tier, requested_quota_m, hard_cap_m, allocated_m) "
                "VALUES (?, ?, ?, ?, ?, 0)",
                [(b.bank_id, b.name, b.priority_tier, b.requested_quota_m, b.hard_cap_m) for b in SEED_BANKS],
            )
            conn.executemany(
                "INSERT INTO recall_notices(notice_id, unlock_wave, bank_id, adjustment_type, new_value, rationale) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(n.notice_id, n.unlock_wave, n.bank_id, n.adjustment_type, n.new_value, n.rationale) for n in SEED_RECALLS],
            )

    def _load_meta(self, conn: sqlite3.Connection) -> CorridorMeta:
        kv = {row["k"]: row["v"] for row in conn.execute("SELECT k, v FROM corridor_state").fetchall()}
        return CorridorMeta(
            corridor_id=kv["corridor_id"],
            phase=WavePhase(int(kv["current_wave"])),
            wave_ceiling_m=int(kv["wave_ceiling_m"]),
            residual_cap_m=int(kv["residual_cap_m"]),
            converged=kv["converged"] == "1",
            sealed=kv["sealed"] == "1",
            corridor_seal_digest=kv["corridor_seal_digest"],
            call_count=int(kv["call_count"]),
            budget_exceeded=kv["budget_exceeded"] == "1",
            seq=int(kv["seq"]),
        )

    def _put_meta(self, conn: sqlite3.Connection, updates: dict[str, str]) -> None:
        conn.executemany(
            "UPDATE corridor_state SET v = ? WHERE k = ?",
            [(val, key) for key, val in updates.items()],
        )

    def _fetch_banks(self, conn: sqlite3.Connection) -> list[BankPosition]:
        rows = conn.execute(
            "SELECT bank_id, name, priority_tier, requested_quota_m, hard_cap_m, allocated_m "
            "FROM regional_banks ORDER BY bank_id ASC"
        ).fetchall()
        return [
            BankPosition(
                bank_id=r["bank_id"],
                name=r["name"],
                priority_tier=int(r["priority_tier"]),
                requested_quota_m=int(r["requested_quota_m"]),
                hard_cap_m=int(r["hard_cap_m"]),
                allocated_m=int(r["allocated_m"]),
            )
            for r in rows
        ]

    def _fetch_recalls_up_to(self, conn: sqlite3.Connection, wave_num: int) -> list[RecallNotice]:
        rows = conn.execute(
            "SELECT notice_id, unlock_wave, bank_id, adjustment_type, new_value, rationale "
            "FROM recall_notices WHERE unlock_wave <= ? ORDER BY unlock_wave ASC, notice_id ASC",
            (wave_num,),
        ).fetchall()
        return [
            RecallNotice(
                notice_id=r["notice_id"],
                unlock_wave=int(r["unlock_wave"]),
                bank_id=r["bank_id"],
                adjustment_type=r["adjustment_type"],
                new_value=int(r["new_value"]),
                rationale=r["rationale"],
            )
            for r in rows
        ]

    def _record_audit(
        self,
        seq: int,
        method: str,
        path: str,
        outcome: ServiceOutcome,
        wave_before: int,
        wave_after: int,
        req_body: dict[str, Any],
        budget_used: int,
    ) -> None:
        summary = {k: outcome.payload[k] for k in AUDIT_SUMMARY_FIELDS if k in outcome.payload}
        line = json.dumps(
            {
                "seq": seq,
                "method": method,
                "path": path,
                "status": outcome.status_code,
                "wave_before": wave_before,
                "wave_after": wave_after,
                "budget_used": budget_used,
                "req": req_body,
                "resp_summary": summary,
            },
            sort_keys=True,
        )
        with self._audit_file.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def execute(self, method: str, path: str, body: dict[str, Any]) -> ServiceOutcome:
        with self._guard, self._open_db() as conn:
            meta = self._load_meta(conn)
            next_seq = meta.seq + 1
            next_calls = meta.call_count + 1
            wave_before = meta.phase.value
            self._put_meta(conn, {"seq": str(next_seq), "call_count": str(next_calls)})

            if next_calls > CALL_BUDGET:
                self._put_meta(conn, {"budget_exceeded": "1"})
                outcome = ServiceOutcome(
                    429,
                    {"error": "budget_exceeded", "call_budget": CALL_BUDGET, "budget_used": next_calls},
                )
                self._record_audit(next_seq, method, path, outcome, wave_before, wave_before, body, next_calls)
                return outcome

            handler = self._routes.get((method, path))
            if handler is None:
                outcome = ServiceOutcome(404, {"error": "not_found", "path": path})
            else:
                outcome = handler(conn, meta, body)

            wave_after = self._load_meta(conn).phase.value
            self._record_audit(next_seq, method, path, outcome, wave_before, wave_after, body, next_calls)
            return outcome

    def _on_get_config(self, conn: sqlite3.Connection, meta: CorridorMeta, body: dict[str, Any]) -> ServiceOutcome:
        return ServiceOutcome(
            200,
            {
                "corridor_id": CORRIDOR_ID,
                "max_waves": MAX_WAVES,
                "call_budget": CALL_BUDGET,
                "current_wave": meta.phase.value,
                "wave_ceiling_m": meta.wave_ceiling_m,
                "converged": meta.converged,
                "sealed": meta.sealed,
            },
        )

    def _on_get_banks(self, conn: sqlite3.Connection, meta: CorridorMeta, body: dict[str, Any]) -> ServiceOutcome:
        positions = self._fetch_banks(conn)
        return ServiceOutcome(
            200,
            {
                "corridor_id": CORRIDOR_ID,
                "wave": meta.phase.value,
                "wave_ceiling_m": meta.wave_ceiling_m,
                "converged": meta.converged,
                "sealed": meta.sealed,
                "banks": [asdict(pos) for pos in positions],
            },
        )

    def _on_get_recalls(self, conn: sqlite3.Connection, meta: CorridorMeta, body: dict[str, Any]) -> ServiceOutcome:
        notices = self._fetch_recalls_up_to(conn, meta.phase.value)
        return ServiceOutcome(
            200,
            {
                "corridor_id": CORRIDOR_ID,
                "wave": meta.phase.value,
                "unlocked_count": len(notices),
                "recalls": [asdict(notice) for notice in notices],
            },
        )

    def _on_post_quotas(self, conn: sqlite3.Connection, meta: CorridorMeta, body: dict[str, Any]) -> ServiceOutcome:
        if meta.stage is CorridorStage.SEALED:
            return ServiceOutcome(409, {"error": "corridor_already_sealed"})
        submitted_wave = body.get("wave")
        if submitted_wave != meta.phase.value:
            return ServiceOutcome(
                409,
                {"error": "wave_mismatch", "expected_wave": meta.phase.value, "got_wave": submitted_wave},
            )
        raw_quotas = body.get("quotas_m")
        if not isinstance(raw_quotas, dict):
            return ServiceOutcome(400, {"error": "invalid_quotas_payload"})

        by_id = {b.bank_id: b for b in self._fetch_banks(conn)}
        if set(raw_quotas) != set(by_id):
            return ServiceOutcome(400, {"error": "bank_set_mismatch"})

        validated: dict[str, int] = {}
        for bid, amount in raw_quotas.items():
            if type(amount) is not int or amount < 0:
                return ServiceOutcome(400, {"error": f"invalid_quota:{bid}"})
            limit = by_id[bid].effective_demand_m
            if amount > limit:
                return ServiceOutcome(
                    422,
                    {"error": f"exceeds_effective_demand:{bid}", "max_allowed": limit, "submitted": amount},
                )
            validated[bid] = amount

        residual = meta.wave_ceiling_m - sum(validated.values())
        if residual != 0:
            return ServiceOutcome(
                422,
                {"error": "nonzero_residual_cap", "wave_ceiling_m": meta.wave_ceiling_m, "residual_cap_m": residual},
            )

        conn.executemany(
            "UPDATE regional_banks SET allocated_m = ? WHERE bank_id = ?",
            [(amt, bid) for bid, amt in validated.items()],
        )
        conn.execute(
            "INSERT OR REPLACE INTO wave_quotas(wave_num, quotas_json, ceiling_m, residual_cap_m) VALUES (?, ?, ?, ?)",
            (meta.phase.value, json.dumps(validated, sort_keys=True), meta.wave_ceiling_m, residual),
        )
        self._put_meta(conn, {"residual_cap_m": str(residual)})
        return ServiceOutcome(
            200,
            {
                "corridor_id": CORRIDOR_ID,
                "wave": meta.phase.value,
                "wave_ceiling_m": meta.wave_ceiling_m,
                "residual_cap_m": residual,
                "status": "WAVE_QUOTAS_RECORDED",
            },
        )

    def _on_post_advance(self, conn: sqlite3.Connection, meta: CorridorMeta, body: dict[str, Any]) -> ServiceOutcome:
        if meta.stage is CorridorStage.SEALED:
            return ServiceOutcome(409, {"error": "corridor_already_sealed"})
        if meta.stage is CorridorStage.CONVERGED:
            return ServiceOutcome(
                200,
                {"corridor_id": CORRIDOR_ID, "wave": meta.phase.value, "residual_cap_m": 0, "converged": True},
            )

        saved_row = conn.execute(
            "SELECT quotas_json FROM wave_quotas WHERE wave_num = ?", (meta.phase.value,)
        ).fetchone()
        if saved_row is None:
            return ServiceOutcome(409, {"error": "wave_quotas_not_submitted", "wave": meta.phase.value})

        expected = compute_waterfall_allocations(self._fetch_banks(conn), meta.wave_ceiling_m)
        if json.loads(saved_row["quotas_json"]) != expected:
            return ServiceOutcome(422, {"error": "tier_priority_violation", "wave": meta.phase.value})

        next_phase = meta.phase.following()
        if next_phase is not None:
            next_ceiling = next_phase.ceiling_m
            self._put_meta(
                conn,
                {
                    "current_wave": str(next_phase.value),
                    "wave_ceiling_m": str(next_ceiling),
                    "residual_cap_m": str(next_ceiling),
                },
            )
            unlocks = conn.execute(
                "SELECT bank_id, adjustment_type, new_value FROM recall_notices WHERE unlock_wave = ?",
                (next_phase.value,),
            ).fetchall()
            for item in unlocks:
                adj = RecallAdjustment(item["adjustment_type"])
                col = "hard_cap_m" if adj is RecallAdjustment.CAP_RECALL else "priority_tier"
                conn.execute(
                    f"UPDATE regional_banks SET {col} = ? WHERE bank_id = ?",
                    (int(item["new_value"]), item["bank_id"]),
                )
            return ServiceOutcome(
                200,
                {
                    "corridor_id": CORRIDOR_ID,
                    "wave": next_phase.value,
                    "wave_ceiling_m": next_ceiling,
                    "residual_cap_m": next_ceiling,
                    "converged": False,
                    "unlocked_count": len(unlocks),
                },
            )

        self._put_meta(conn, {"converged": "1", "residual_cap_m": "0"})
        return ServiceOutcome(
            200,
            {
                "corridor_id": CORRIDOR_ID,
                "wave": meta.phase.value,
                "wave_ceiling_m": meta.wave_ceiling_m,
                "residual_cap_m": 0,
                "converged": True,
                "unlocked_count": 0,
            },
        )

    def _on_post_seal(self, conn: sqlite3.Connection, meta: CorridorMeta, body: dict[str, Any]) -> ServiceOutcome:
        if not meta.converged:
            return ServiceOutcome(
                409,
                {"error": "cannot_seal_before_convergence", "wave": meta.phase.value, "converged": False},
            )
        final_quotas = {b.bank_id: b.allocated_m for b in self._fetch_banks(conn)}
        recalled = sorted(
            r["bank_id"]
            for r in conn.execute(
                "SELECT bank_id FROM recall_notices WHERE adjustment_type = ?",
                (RecallAdjustment.CAP_RECALL.value,),
            ).fetchall()
        )
        promoted = sorted(
            r["bank_id"]
            for r in conn.execute(
                "SELECT bank_id FROM recall_notices WHERE adjustment_type = ?",
                (RecallAdjustment.TIER_PROMOTION.value,),
            ).fetchall()
        )
        digest = compute_seal_digest(meta.wave_ceiling_m, recalled, promoted, final_quotas)
        self._put_meta(conn, {"sealed": "1", "corridor_seal_digest": digest})
        return ServiceOutcome(
            200,
            {
                "corridor_id": CORRIDOR_ID,
                "waves_settled": MAX_WAVES,
                "final_ceiling_m": meta.wave_ceiling_m,
                "residual_cap_m": 0,
                "recalled_banks": recalled,
                "promoted_banks": promoted,
                "final_quotas_m": final_quotas,
                "converged": True,
                "sealed": True,
                "corridor_seal_digest": digest,
            },
        )
