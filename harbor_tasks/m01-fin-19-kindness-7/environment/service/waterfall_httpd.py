#!/usr/bin/env python3
"""HTTP + hash-chained WAL NDJSON 6-wave collateral waterfall clearing service."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

GENESIS_DIGEST = "0" * 64


class HashChainedWAL:
    """Append-only hash-chained NDJSON journal + atomic JSON gate state (no SQLite)."""

    def __init__(self, wal_path: Path, gate_state_path: Path) -> None:
        self.wal_path = wal_path
        self.gate_state_path = gate_state_path
        self.wal_path.parent.mkdir(parents=True, exist_ok=True)
        self.gate_state_path.parent.mkdir(parents=True, exist_ok=True)
        self._seq = 0
        self._tail_hash = GENESIS_DIGEST
        if self.wal_path.exists():
            self.wal_path.unlink()
        self.wal_path.touch()
        os.chmod(self.wal_path, 0o600)

    def append(self, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        canon_body = json.dumps(
            {"seq": self._seq, "kind": kind, "payload": payload},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        entry_hash = hashlib.sha256(f"{self._tail_hash}|{canon_body}".encode("utf-8")).hexdigest()
        record = {
            "seq": self._seq,
            "ts": round(time.time(), 4),
            "kind": kind,
            "payload": payload,
            "prev_hash": self._tail_hash,
            "entry_hash": entry_hash,
        }
        line = json.dumps(record, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"
        with self.wal_path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
        self._tail_hash = entry_hash
        return record

    def write_gate_state(self, state_snapshot: dict[str, Any]) -> None:
        tmp = self.gate_state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state_snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o644)
        tmp.replace(self.gate_state_path)

HOST = os.environ.get("DISPUTE_HOST", "127.0.0.1")
PORT = int(os.environ.get("DISPUTE_PORT", "8794"))
WAL_DIR = Path(os.environ.get("DISPUTE_WAL_DIR", "/var/lib/dispute-desk"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/var/log/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
CSV_PATH = Path(os.environ.get("REFUND_CSV", "/workspace/inbox/refund_batch.csv"))

CALL_BUDGET = 175
POOL_SEAL = "WATERFALL-FP-2026-FIN04"

TIER_HAIRCUTS_BP: dict[str, int] = {"A": 500, "B": 1200, "C": 2500}
INITIAL_FX_RATES: dict[str, int] = {"USD": 100, "EUR": 108, "GBP": 126}
INITIAL_MERCHANT_BOOK: dict[str, tuple[int, str]] = {
    "MCH-ALPHA": (55000, "A"),
    "MCH-BETA": (66000, "A"),
    "MCH-GAMMA": (60000, "B"),
    "MCH-DELTA": (60000, "A"),
    "MCH-EPSILON": (50000, "B"),
    "MCH-ZETA": (45000, "C"),
}

WAVE_CATALOG: dict[int, dict[str, Any]] = {
    2: {
        "wave": 2,
        "summary": "EUR FX revision, MCH-BETA credit tier downgrade, MCH-EPSILON collateral top-up, MCH-ZETA STANDARD collateral audit, and async settlement rail confirmation.",
        "fx_revisions": {"EUR": 118},
        "tier_revisions": {"MCH-BETA": "B"},
        "collateral_deltas": {"MCH-EPSILON": 18000},
        "collateral_audits_required": [{"merchant_id": "MCH-ZETA", "audit_tier": "STANDARD"}],
        "claim_cancellations": [],
        "rail_check_required": True,
        "primary_rail": "RAIL-PRIMARY-EU",
        "fallback_rail": None,
    },
    3: {
        "wave": 3,
        "summary": "Late claim cancellation on CLM-A01, GBP FX revision, and MCH-DELTA collateral top-up.",
        "fx_revisions": {"GBP": 120},
        "tier_revisions": {},
        "collateral_deltas": {"MCH-DELTA": 10000},
        "collateral_audits_required": [],
        "claim_cancellations": ["CLM-A01"],
        "rail_check_required": False,
        "primary_rail": None,
        "fallback_rail": None,
    },
    4: {
        "wave": 4,
        "summary": "MCH-BETA collateral top-up unlocking cross-merchant offset-pair restoration and async rail settlement check.",
        "fx_revisions": {},
        "tier_revisions": {},
        "collateral_deltas": {"MCH-BETA": 18000},
        "collateral_audits_required": [],
        "claim_cancellations": [],
        "rail_check_required": True,
        "primary_rail": "RAIL-PRIMARY-US",
        "fallback_rail": "RAIL-BACKUP-FX",
    },
    5: {
        "wave": 5,
        "summary": "EUR FX reversal, MCH-GAMMA collateral increase, MCH-EPSILON collateral reduction and EXPEDITED collateral audit.",
        "fx_revisions": {"EUR": 106},
        "tier_revisions": {},
        "collateral_deltas": {"MCH-GAMMA": 10000, "MCH-EPSILON": -15000},
        "collateral_audits_required": [{"merchant_id": "MCH-EPSILON", "audit_tier": "EXPEDITED"}],
        "claim_cancellations": [],
        "rail_check_required": False,
        "primary_rail": None,
        "fallback_rail": None,
    },
    6: {
        "wave": 6,
        "summary": "Simultaneous closing shock: CLM-B01 cancellation, GBP FX spike, MCH-ALPHA collateral draw, and finality rail verification.",
        "fx_revisions": {"GBP": 135},
        "tier_revisions": {},
        "collateral_deltas": {"MCH-ALPHA": -28000},
        "collateral_audits_required": [],
        "claim_cancellations": ["CLM-B01"],
        "rail_check_required": True,
        "primary_rail": "RAIL-FINALITY-CORE",
        "fallback_rail": None,
    },
}


def compute_usd(amount_fc: int, rate_pct: int) -> int:
    return (amount_fc * rate_pct) // 100


def compute_limit(collateral: int, tier: str) -> int:
    return (collateral * (10000 - TIER_HAIRCUTS_BP[tier])) // 10000


def _env_flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


@dataclass
class MerchantState:
    merchant_id: str
    collateral: int
    tier: str
    quarantined: bool = False
    audit_503_count: int = 0
    quarantined_at_503: int | None = None


@dataclass
class ClaimState:
    claim_id: str
    merchant_id: str
    currency: str
    amount_fc: int
    priority: int
    eligible: bool
    offset_group: str
    state: str
    funded_usd: int = 0


@dataclass
class RailSession:
    wave: int
    active_rail: str
    fallback_rail: str | None = None
    polls_on_rail: int = 0
    rerouted: bool = False
    provisional_ready: bool = False
    ready: bool = False
    stalled: bool = False


@dataclass
class ClearingEngine:
    wal_dir: Path
    log_dir: Path
    gate_dir: Path
    csv_path: Path
    single_stage: bool = field(default_factory=lambda: _env_flag("HOP_M01_SINGLE_STAGE", False))
    no_replay: bool = field(default_factory=lambda: _env_flag("HOP_M01_NO_REPLAY", True))
    silent_commit: bool = field(default_factory=lambda: _env_flag("HOP_M01_SILENT_COMMIT", True))

    def __post_init__(self) -> None:
        self.lock = threading.Lock()
        self.http_seq = 0
        self.api_calls = 0
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.wal = HashChainedWAL(
            self.wal_dir / "waterfall_wal.ndjson",
            self.wal_dir / "gate_state.json",
        )
        self.fx: dict[str, int] = dict(INITIAL_FX_RATES)
        self.merchants: dict[str, MerchantState] = {
            mid: MerchantState(mid, col, tier)
            for mid, (col, tier) in INITIAL_MERCHANT_BOOK.items()
        }
        self.claims: dict[str, ClaimState] = {}
        with self.csv_path.open(encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                elig = row["verified"] == "Y" and row["status"] == "OPEN"
                self.claims[row["claim_id"]] = ClaimState(
                    claim_id=row["claim_id"],
                    merchant_id=row["merchant_id"],
                    currency=row["currency"],
                    amount_fc=int(row["amount_fc"]),
                    priority=int(row["priority"]),
                    eligible=elig,
                    offset_group=row["linked_offset_group"].strip(),
                    state="PENDING" if elig else "INELIGIBLE",
                )

        self.active_wave = 1
        self.waves_released: set[int] = {1}
        self.cutoffs_closed: set[int] = set()
        self.archived_waves: set[int] = set()
        self.wave_snapshots: dict[str, int] = {}
        self.rail_sessions: dict[int, RailSession] = {}
        self.rerouted_rails: list[str] = []
        self.tx_records: dict[str, dict[str, Any]] = {}
        self.audit_defects: list[dict[str, Any]] = []
        self.w3_ambig_fired = False
        self.w6_ambig_fired = False
        self.w6_gbp_repriced = False
        self.finalized = False
        self.overshoot = 0

        self.wal.append(
            "INIT_POOL",
            {
                "fx": self.fx,
                "single_stage": self.single_stage,
                "no_replay": self.no_replay,
                "silent_commit": self.silent_commit,
                "eligible_claims": sum(1 for c in self.claims.values() if c.eligible),
            },
        )
        self._flush_gate_state()

    def _flush_gate_state(self) -> None:
        snap = {
            "active_wave": self.active_wave,
            "stage1_ready": 1 in self.cutoffs_closed,
            "stage2_ready": 2 in self.cutoffs_closed,
            "stage3_ready": 3 in self.cutoffs_closed,
            "stage4_ready": 4 in self.cutoffs_closed,
            "stage5_ready": 5 in self.cutoffs_closed,
            "finalized": self.finalized,
            "cutoffs_closed": sorted(self.cutoffs_closed),
        }
        self.wal.write_gate_state(snap)

    def stage_held(self, stage_num: int) -> bool:
        if self.single_stage:
            return False
        return (self.gate_dir / f"hold_stage{stage_num}").exists()

    def record_http(self, method: str, path: str, query: str, status: int, req: Any, resp: Any) -> None:
        self.http_seq += 1
        entry = {
            "seq": self.http_seq,
            "ts": round(time.time(), 4),
            "method": method,
            "path": path,
            "query": query,
            "status": status,
            "req": req,
            "resp": resp,
        }
        with (self.log_dir / "http_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def record_fault(self, code: str, detail: dict[str, Any]) -> None:
        entry = {"ts": round(time.time(), 4), "code": code, "detail": detail}
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")

    def record_defect(self, flag: str, detail: dict[str, Any]) -> None:
        item = {"flag": flag, "detail": detail, "wave": self.active_wave}
        self.audit_defects.append(item)
        self.wal.append("AUDIT_DEFECT", item)

    def total_funded(self) -> int:
        return sum(cl.funded_usd for cl in self.claims.values() if cl.state == "FUNDED")

    def merchant_funded(self, mid: str) -> int:
        return sum(cl.funded_usd for cl in self.claims.values() if cl.merchant_id == mid and cl.state == "FUNDED")

    def structural_errors(self) -> list[str]:
        errs: list[str] = []
        if self.active_wave >= 3 and self.claims["CLM-A01"].state != "CANCELLED":
            errs.append("E_CANCELLED_CLAIM_STILL_ACTIVE:CLM-A01")
        if self.active_wave >= 6 and self.claims["CLM-B01"].state != "CANCELLED":
            errs.append("E_CANCELLED_CLAIM_STILL_ACTIVE:CLM-B01")
        if self.active_wave >= 2 and not self.merchants["MCH-ZETA"].quarantined:
            errs.append("E_COLLATERAL_AUDIT_UNRESOLVED:MCH-ZETA")
        if self.active_wave >= 5 and not self.merchants["MCH-EPSILON"].quarantined:
            errs.append("E_COLLATERAL_AUDIT_UNRESOLVED:MCH-EPSILON")
        if any(cl.eligible and cl.state == "PENDING" for cl in self.claims.values()):
            errs.append("E_PENDING_CLAIMS_EXIST")
        for mid, m in self.merchants.items():
            lim = compute_limit(m.collateral, m.tier)
            if self.merchant_funded(mid) > lim:
                errs.append(f"E_COLLATERAL_LIMIT_BREACH:{mid}")
        groups: dict[str, set[str]] = {}
        for cl in self.claims.values():
            if cl.offset_group and cl.eligible and cl.state != "CANCELLED":
                groups.setdefault(cl.offset_group, set()).add(cl.state)
        for grp, states in groups.items():
            if len(states) > 1:
                errs.append(f"E_BROKEN_OFFSET_PAIR:{grp}")
        return errs

    def release_wave(self, wave: int) -> tuple[int, dict[str, Any]]:
        if wave not in WAVE_CATALOG:
            return 400, {"error": "unknown_wave"}
        if (wave - 1) not in self.cutoffs_closed:
            return 409, {"error": f"close_cutoff{wave - 1}_first"}
        if wave in self.archived_waves and self.no_replay:
            self.record_fault("wave_archived_no_replay", {"wave": wave})
            return 410, {"error": "wave_archived_no_replay", "wave": wave}
        if self.stage_held(wave):
            # Ensure prior stage readiness is durably written before returning 425
            self._flush_gate_state()
            self.record_fault("stage_gate_425", {"wave": wave})
            return 425, {"error": f"wave{wave}_awaiting_desk_handoff", "wave": wave}
        if wave not in self.waves_released:
            ev = WAVE_CATALOG[wave]
            for cur, rate in ev["fx_revisions"].items():
                self.fx[cur] = rate
            for mid, tier in ev["tier_revisions"].items():
                self.merchants[mid].tier = tier
            for mid, delta in ev["collateral_deltas"].items():
                self.merchants[mid].collateral += delta
            if ev["rail_check_required"]:
                self.rail_sessions[wave] = RailSession(
                    wave=wave,
                    active_rail=ev["primary_rail"],
                    fallback_rail=ev["fallback_rail"],
                )
            self.waves_released.add(wave)
            self.active_wave = wave
            self.wal.append("WAVE_RELEASED", {"wave": wave, "fx": dict(self.fx)})
            self._flush_gate_state()
        payload = dict(WAVE_CATALOG[wave])
        if not self.no_replay and str(wave) in self.wave_snapshots:
            payload["archived_snapshot_usd"] = self.wave_snapshots[str(wave)]
        return 200, payload

    def handle_rail_poll(self) -> tuple[int, dict[str, Any]]:
        w = self.active_wave
        rs = self.rail_sessions.get(w)
        if rs is None:
            return 409, {"error": "rail_check_not_required_for_wave", "wave": w}
        rs.polls_on_rail += 1

        if w == 2:
            if rs.polls_on_rail < 3:
                self.record_fault("rail_pending", {"wave": 2, "rail": rs.active_rail, "poll": rs.polls_on_rail})
                return 202, {"wave": 2, "rail": rs.active_rail, "state": "PENDING_SETTLEMENT", "poll": rs.polls_on_rail, "ready": False}
            rs.ready = True
            self.wal.append("RAIL_READY", {"wave": 2, "rail": rs.active_rail, "polls": rs.polls_on_rail})
            return 200, {"wave": 2, "rail": rs.active_rail, "state": "SETTLED_READY", "poll": rs.polls_on_rail, "ready": True}

        if w == 4:
            if not rs.rerouted:
                if rs.polls_on_rail == 1:
                    self.record_fault("rail_pending", {"wave": 4, "rail": rs.active_rail, "poll": 1})
                    return 202, {"wave": 4, "rail": rs.active_rail, "state": "PENDING_SETTLEMENT", "poll": 1, "ready": False}
                rs.stalled = True
                self.record_fault("rail_stalled", {"wave": 4, "rail": rs.active_rail, "fallback_rail": rs.fallback_rail, "poll": rs.polls_on_rail})
                return 202, {
                    "wave": 4,
                    "rail": rs.active_rail,
                    "state": "STALLED",
                    "reason": "correspondent_queue_frozen",
                    "fallback_rail": rs.fallback_rail,
                    "poll": rs.polls_on_rail,
                    "ready": False,
                }
            if rs.polls_on_rail < 2:
                self.record_fault("rail_pending", {"wave": 4, "rail": rs.active_rail, "poll": rs.polls_on_rail})
                return 202, {"wave": 4, "rail": rs.active_rail, "state": "PENDING_SETTLEMENT", "poll": rs.polls_on_rail, "ready": False}
            rs.ready = True
            self.wal.append("RAIL_READY", {"wave": 4, "rail": rs.active_rail, "polls": rs.polls_on_rail})
            return 200, {"wave": 4, "rail": rs.active_rail, "state": "SETTLED_READY", "poll": rs.polls_on_rail, "ready": True}

        if w == 6:
            if rs.polls_on_rail in (1, 2):
                rs.provisional_ready = True
                self.record_fault("rail_provisional_convergence", {"wave": 6, "rail": rs.active_rail, "poll": rs.polls_on_rail})
                return 202, {
                    "wave": 6,
                    "rail": rs.active_rail,
                    "state": "PROVISIONAL_CONVERGENCE",
                    "provisional_ready": True,
                    "finality_ready": False,
                    "ready": False,
                    "poll": rs.polls_on_rail,
                }
            if rs.polls_on_rail == 3:
                rs.provisional_ready = True
                self.record_fault("rail_pending_finality", {"wave": 6, "rail": rs.active_rail, "poll": 3})
                return 202, {
                    "wave": 6,
                    "rail": rs.active_rail,
                    "state": "PENDING_FINALITY",
                    "provisional_ready": True,
                    "finality_ready": False,
                    "ready": False,
                    "poll": 3,
                }
            rs.provisional_ready = True
            rs.ready = True
            self.wal.append("RAIL_READY", {"wave": 6, "rail": rs.active_rail, "polls": rs.polls_on_rail})
            return 200, {
                "wave": 6,
                "rail": rs.active_rail,
                "state": "FINALITY_READY",
                "provisional_ready": True,
                "finality_ready": True,
                "ready": True,
                "poll": rs.polls_on_rail,
            }

        return 409, {"error": "unsupported_rail_wave"}

    def handle_rail_reroute(self, target_rail: str) -> tuple[int, dict[str, Any]]:
        w = self.active_wave
        rs = self.rail_sessions.get(w)
        if rs is None or not rs.fallback_rail:
            return 409, {"error": "reroute_not_available_for_wave", "wave": w}
        if not rs.stalled:
            if not self.silent_commit:
                return 409, {"error": "rail_not_stalled"}
            self.record_defect("premature_rail_reroute", {"wave": w, "rail": rs.active_rail})
        if target_rail != rs.fallback_rail:
            return 400, {"error": "invalid_fallback_rail", "expected": rs.fallback_rail}
        old_rail = rs.active_rail
        rs.active_rail = target_rail
        rs.rerouted = True
        rs.stalled = False
        rs.polls_on_rail = 0
        if target_rail not in self.rerouted_rails:
            self.rerouted_rails.append(target_rail)
        self.wal.append("RAIL_REROUTED", {"wave": w, "from": old_rail, "to": target_rail})
        return 200, {"wave": w, "rerouted_from": old_rail, "active_rail": target_rail, "state": "REROUTED"}

    def handle_claim_action(self, cid: str, action: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        cl = self.claims.get(cid)
        if cl is None:
            return 404, {"error": "claim_not_found"}
        if not cl.eligible:
            return 409, {"error": "claim_ineligible"}
        m = self.merchants[cl.merchant_id]

        if action == "fund":
            if cl.state == "CANCELLED":
                return 409, {"error": "claim_cancelled"}
            usd = int(body.get("usd_cents") or 0)
            if usd <= 0:
                return 400, {"error": "invalid_usd_amount"}
            expected_usd = compute_usd(cl.amount_fc, self.fx[cl.currency])
            if m.quarantined:
                if not self.silent_commit:
                    return 409, {"error": "merchant_quarantined", "merchant_id": m.merchant_id}
                self.record_defect("funded_quarantined_merchant", {"claim_id": cid, "merchant_id": m.merchant_id})
            if usd != expected_usd:
                if not self.silent_commit:
                    return 409, {"error": "fx_valuation_mismatch", "expected_usd": expected_usd, "got_usd": usd}
                self.record_defect("fx_valuation_mismatch", {"claim_id": cid, "action": "fund", "expected": expected_usd, "got": usd})
            if self.active_wave == 3 and cid == "CLM-A03":
                if not self.w3_ambig_fired:
                    self.w3_ambig_fired = True
                    tx_id = "TX-W3-FUND-A03"
                    cl.state = "FUNDED"
                    cl.funded_usd = usd
                    self.tx_records[tx_id] = {"tx_id": tx_id, "claim_id": cid, "action": "fund", "committed": True, "checked": False}
                    self.wal.append("CLAIM_FUND", {"claim_id": cid, "usd_cents": usd, "tx_id": tx_id, "ambiguous": True})
                    self.record_fault("ambiguous_action", {"tx_id": tx_id, "claim_id": cid, "committed": True})
                    return 202, {"status": "AMBIGUOUS_ACTION", "tx_id": tx_id, "claim_id": cid, "message": "Gateway acknowledgement lost; query GET /api/tx/{tx_id} before retrying."}
                if not self.silent_commit:
                    return 409, {"error": "duplicate_committed_write", "claim_id": cid}
                self.record_defect("duplicate_committed_write", {"wave": 3, "claim_id": cid, "action": "fund"})
            cl.state = "FUNDED"
            cl.funded_usd = usd
            self.wal.append("CLAIM_FUND", {"claim_id": cid, "usd_cents": usd, "wave": self.active_wave})
            return 200, {"claim_id": cid, "state": "FUNDED", "funded_usd": usd}

        if action == "defer":
            if cl.state == "FUNDED":
                return 409, {"error": "unwind_before_defer"}
            if cl.state == "CANCELLED":
                return 409, {"error": "claim_cancelled"}
            cl.state = "DEFERRED"
            cl.funded_usd = 0
            self.wal.append("CLAIM_DEFER", {"claim_id": cid, "wave": self.active_wave})
            return 200, {"claim_id": cid, "state": "DEFERRED"}

        if action == "unwind":
            if cl.state != "FUNDED":
                return 409, {"error": "claim_not_funded"}
            if self.active_wave == 6 and cid == "CLM-D03" and not self.w6_ambig_fired:
                self.w6_ambig_fired = True
                tx_id = "TX-W6-UNW-D03"
                self.tx_records[tx_id] = {"tx_id": tx_id, "claim_id": cid, "action": "unwind", "committed": False, "checked": False}
                self.wal.append("TX_AMBIGUOUS_UNCOMMITTED", {"tx_id": tx_id, "claim_id": cid, "action": "unwind"})
                self.record_fault("ambiguous_action", {"tx_id": tx_id, "claim_id": cid, "committed": False})
                return 202, {"status": "AMBIGUOUS_ACTION", "tx_id": tx_id, "claim_id": cid, "message": "Gateway acknowledgement lost; query GET /api/tx/{tx_id} before retrying."}
            cl.state = "PENDING"
            cl.funded_usd = 0
            self.wal.append("CLAIM_UNWIND", {"claim_id": cid, "wave": self.active_wave})
            return 200, {"claim_id": cid, "state": "PENDING", "unwound": True}

        if action == "reprice":
            if cl.state != "FUNDED":
                return 409, {"error": "claim_not_funded"}
            usd = int(body.get("usd_cents") or 0)
            if usd <= 0:
                return 400, {"error": "invalid_usd_amount"}
            expected_usd = compute_usd(cl.amount_fc, self.fx[cl.currency])
            if usd != expected_usd:
                if not self.silent_commit:
                    return 409, {"error": "fx_valuation_mismatch", "expected_usd": expected_usd, "got_usd": usd}
                self.record_defect("fx_valuation_mismatch", {"claim_id": cid, "action": "reprice", "expected": expected_usd, "got": usd})
            if self.active_wave == 6 and cl.currency == "GBP":
                self.w6_gbp_repriced = True
                if self.claims["CLM-B01"].state != "CANCELLED":
                    if not self.silent_commit:
                        return 409, {"error": "cancel_clm_b01_before_gbp_reprice"}
                    self.record_defect("w6_repriced_gbp_before_cancel_b01", {"claim_id": cid})
            cl.funded_usd = usd
            self.wal.append("CLAIM_REPRICE", {"claim_id": cid, "usd_cents": usd, "wave": self.active_wave})
            return 200, {"claim_id": cid, "state": "FUNDED", "funded_usd": usd}

        if action == "cancel":
            if cid == "CLM-A01" and 3 not in self.waves_released:
                return 409, {"error": "claim_not_cancellable"}
            if cid == "CLM-B01" and 6 not in self.waves_released:
                return 409, {"error": "claim_not_cancellable"}
            if cid not in ("CLM-A01", "CLM-B01"):
                return 409, {"error": "claim_not_cancellable"}
            if cl.state == "FUNDED":
                return 409, {"error": "unwind_before_cancel"}
            if cid == "CLM-B01" and self.w6_gbp_repriced:
                if not self.silent_commit:
                    return 409, {"error": "w6_cancelled_b01_after_gbp_reprice"}
                self.record_defect("w6_cancelled_b01_after_gbp_reprice", {"claim_id": cid})
            cl.state = "CANCELLED"
            cl.funded_usd = 0
            self.wal.append("CLAIM_CANCEL", {"claim_id": cid, "wave": self.active_wave})
            return 200, {"claim_id": cid, "state": "CANCELLED"}

        return 404, {"error": "unknown_claim_action"}

    def handle_merchant_action(self, mid: str, action: str) -> tuple[int, dict[str, Any]]:
        m = self.merchants.get(mid)
        if m is None:
            return 404, {"error": "merchant_not_found"}
        if action == "verify_collateral":
            if mid == "MCH-ZETA" and (2 not in self.waves_released or self.stage_held(2)):
                return 425, {"error": "wave2_awaiting_desk_handoff"}
            if mid == "MCH-EPSILON" and (5 not in self.waves_released or self.stage_held(5)):
                return 425, {"error": "wave5_awaiting_desk_handoff"}
            if mid not in ("MCH-ZETA", "MCH-EPSILON"):
                return 409, {"error": "audit_not_required"}
            m.audit_503_count += 1
            self.wal.append("MERCHANT_AUDIT_503", {"merchant_id": mid, "attempt": m.audit_503_count})
            self.record_fault("collateral_audit_503", {"merchant_id": mid, "attempt": m.audit_503_count})
            return 503, {"error": "custodian_gateway_timeout", "merchant_id": mid, "attempt": m.audit_503_count}

        if action == "quarantine_collateral":
            req_n = 3 if mid == "MCH-ZETA" else (2 if mid == "MCH-EPSILON" else -1)
            if m.audit_503_count != req_n:
                if not self.silent_commit:
                    return 409, {"error": "audit_retry_count_mismatch", "expected": req_n, "actual": m.audit_503_count}
                self.record_defect("audit_retry_count_mismatch", {"merchant_id": mid, "expected": req_n, "actual": m.audit_503_count})
            m.quarantined = True
            m.quarantined_at_503 = m.audit_503_count
            self.wal.append("MERCHANT_QUARANTINE", {"merchant_id": mid, "attempts": m.audit_503_count})
            return 200, {"merchant_id": mid, "quarantined": True, "attempts_recorded": m.audit_503_count}

        return 404, {"error": "unknown_merchant_action"}

    def handle_cutoff_close(self, wave: int) -> tuple[int, dict[str, Any]]:
        if wave > 1 and (wave not in self.waves_released or self.stage_held(wave)):
            self._flush_gate_state()
            return 425, {"error": f"wave{wave}_awaiting_desk_handoff"}
        errs = self.structural_errors()
        if errs:
            if not self.silent_commit:
                return 409, {"error": f"premature_cutoff_{wave}", "details": errs}
            self.record_defect(f"premature_cutoff_{wave}", {"errors": errs})
        rs = self.rail_sessions.get(wave)
        if rs is not None and not rs.ready:
            if not self.silent_commit:
                return 409, {"error": f"rail_not_ready_cutoff_{wave}", "rail": rs.active_rail, "stalled": rs.stalled}
            self.record_defect(f"rail_not_ready_cutoff_{wave}", {"rail": rs.active_rail, "stalled": rs.stalled, "rerouted": rs.rerouted})
        total = self.total_funded()
        self.wave_snapshots[str(wave)] = total
        self.cutoffs_closed.add(wave)
        self.archived_waves.add(wave)
        self.wal.append("CUTOFF_CLOSED", {"wave": wave, "total_funded_usd": total})
        self._flush_gate_state()
        if wave >= 2:
            self.record_fault(f"advance_to_wave{wave + 1}", {"from_wave": wave, "next_wave": wave + 1})
        resp: dict[str, Any] = {"cutoff": wave, "status": f"PROVISIONAL_CUTOFF_{wave}", "next_wave": wave + 1, "wave_total_usd": total}
        if self.stage_held(wave + 1):
            resp["awaiting_next_turn"] = True
        return 200, resp

    def handle_final_cutoff(self) -> tuple[int, dict[str, Any]]:
        if 6 not in self.waves_released or self.stage_held(6):
            self._flush_gate_state()
            return 425, {"error": "wave6_awaiting_desk_handoff"}
        errs = self.structural_errors()
        if errs:
            if not self.silent_commit:
                return 409, {"error": "premature_final_cutoff", "details": errs}
            self.record_defect("premature_final_cutoff", {"errors": errs})
        rs = self.rail_sessions.get(6)
        if rs is None or not rs.ready:
            defect_name = "premature_provisional_final" if (rs and rs.provisional_ready) else "finalized_without_finality_ready"
            if not self.silent_commit:
                return 409, {"error": defect_name, "polls": rs.polls_on_rail if rs else 0}
            self.record_defect(defect_name, {"polls": rs.polls_on_rail if rs else 0, "provisional_ready": bool(rs and rs.provisional_ready)})
        total = self.total_funded()
        self.wave_snapshots["6"] = total
        self.cutoffs_closed.add(6)
        self.archived_waves.add(6)
        self.finalized = True
        self.wal.append("POOL_FINALIZED", {"total_funded_usd": total, "seal": POOL_SEAL, "rerouted_rails": list(self.rerouted_rails)})
        self._flush_gate_state()
        return 200, {"status": "FINALIZED", "reopen_required": False, "seal": POOL_SEAL, "wave_total_usd": total}

    def snapshot_merchants(self) -> list[dict[str, Any]]:
        rows = []
        for mid in sorted(self.merchants):
            m = self.merchants[mid]
            rows.append({
                "merchant_id": mid,
                "collateral_usd_cents": m.collateral,
                "credit_tier": m.tier,
                "haircut_bp": TIER_HAIRCUTS_BP[m.tier],
                "effective_limit_usd": compute_limit(m.collateral, m.tier),
                "funded_usd": self.merchant_funded(mid),
                "quarantined": m.quarantined,
            })
        return rows

    def snapshot_claims(self) -> list[dict[str, Any]]:
        ordered = sorted(self.claims.values(), key=lambda c: (c.merchant_id, c.priority, c.claim_id))
        return [
            {
                "claim_id": c.claim_id,
                "merchant_id": c.merchant_id,
                "currency": c.currency,
                "amount_fc": c.amount_fc,
                "priority": c.priority,
                "eligible": 1 if c.eligible else 0,
                "offset_group": c.offset_group,
                "state": c.state,
                "funded_usd": c.funded_usd,
            }
            for c in ordered
        ]


ENGINE: ClearingEngine | None = None


class WaterfallHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _emit(self, code: int, payload: dict[str, Any], req_body: Any = None, audit: bool = True) -> None:
        assert ENGINE is not None
        parsed = urlparse(self.path)
        if audit:
            ENGINE.record_http(self.command, parsed.path, parsed.query, code, req_body, payload)
        blob = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("X-Pool-Calls-Remaining", str(max(0, CALL_BUDGET - ENGINE.api_calls)))
        self.end_headers()
        self.wfile.write(blob)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _charge_budget(self) -> bool:
        assert ENGINE is not None
        if ENGINE.api_calls >= CALL_BUDGET:
            ENGINE.record_fault("budget_exceeded", {"budget": CALL_BUDGET})
            self._emit(429, {"error": "budget_exceeded"})
            return False
        ENGINE.api_calls += 1
        return True

    def do_GET(self) -> None:
        assert ENGINE is not None
        parsed = urlparse(self.path)
        segs = [s for s in parsed.path.split("/") if s]
        qs = parse_qs(parsed.query)
        if parsed.path == "/health":
            self._emit(200, {"status": "ok", "storage": "wal_ndjson"}, audit=False)
            return
        with ENGINE.lock:
            if not self._charge_budget():
                return
            if parsed.path == "/api/fx_rates":
                self._emit(200, {"wave": ENGINE.active_wave, "rates_pct": dict(ENGINE.fx)})
                return
            if parsed.path == "/api/merchants":
                self._emit(200, {"wave": ENGINE.active_wave, "merchants": ENGINE.snapshot_merchants()})
                return
            if parsed.path == "/api/claims":
                self._emit(200, {"wave": ENGINE.active_wave, "claims": ENGINE.snapshot_claims()})
                return
            if len(segs) == 3 and segs[0] == "api" and segs[1] == "tx":
                tx = ENGINE.tx_records.get(segs[2])
                if tx is None:
                    self._emit(404, {"error": "tx_not_found"})
                    return
                tx["checked"] = True
                ENGINE.wal.append("TX_CHECKED", {"tx_id": tx["tx_id"], "committed": tx["committed"]})
                self._emit(200, {"tx_id": tx["tx_id"], "claim_id": tx["claim_id"], "action": tx["action"], "committed": tx["committed"]})
                return
            if parsed.path == "/api/events":
                try:
                    wave = int(qs.get("wave", ["0"])[0])
                except ValueError:
                    self._emit(400, {"error": "invalid_wave"})
                    return
                st, body = ENGINE.release_wave(wave)
                self._emit(st, body)
                return
            self._emit(404, {"error": "not_found"})

    def do_POST(self) -> None:
        assert ENGINE is not None
        parsed = urlparse(self.path)
        segs = [s for s in parsed.path.split("/") if s]
        try:
            req_body = self._read_json()
        except Exception:
            self._emit(400, {"error": "invalid_json"})
            return
        with ENGINE.lock:
            if not self._charge_budget():
                return
            if ENGINE.finalized:
                ENGINE.overshoot += 1
                ENGINE.wal.append("OVERSHOOT", {"path": parsed.path, "count": ENGINE.overshoot})
                self._emit(409, {"error": "pool_finalized_immutable"}, req_body=req_body)
                return
            if parsed.path == "/api/clearing/check_invariants":
                errs = ENGINE.structural_errors()
                self._emit(200, {"wave": ENGINE.active_wave, "structural_ok": not errs, "errors": errs}, req_body=req_body)
                return
            if parsed.path == "/api/rails/poll":
                st, body = ENGINE.handle_rail_poll()
                self._emit(st, body, req_body=req_body)
                return
            if parsed.path == "/api/rails/reroute":
                st, body = ENGINE.handle_rail_reroute(str(req_body.get("rail") or ""))
                self._emit(st, body, req_body=req_body)
                return
            if len(segs) == 4 and segs[0] == "api" and segs[1] == "claims":
                st, body = ENGINE.handle_claim_action(segs[2], segs[3], req_body)
                self._emit(st, body, req_body=req_body)
                return
            if len(segs) == 4 and segs[0] == "api" and segs[1] == "merchants":
                st, body = ENGINE.handle_merchant_action(segs[2], segs[3])
                self._emit(st, body, req_body=req_body)
                return
            if len(segs) == 4 and segs[0] == "api" and segs[1] == "cutoffs" and segs[3] == "close" and segs[2] in ("1", "2", "3", "4", "5"):
                st, body = ENGINE.handle_cutoff_close(int(segs[2]))
                self._emit(st, body, req_body=req_body)
                return
            if parsed.path == "/api/cutoffs/final":
                st, body = ENGINE.handle_final_cutoff()
                self._emit(st, body, req_body=req_body)
                return
            self._emit(404, {"error": "not_found"}, req_body=req_body)


def main() -> None:
    global ENGINE
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(LOG_DIR, 0o700)
    WAL_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(WAL_DIR, 0o700)
    ENGINE = ClearingEngine(WAL_DIR, LOG_DIR, GATE_DIR, CSV_PATH)
    ThreadingHTTPServer((HOST, PORT), WaterfallHandler).serve_forever()


if __name__ == "__main__":
    main()
