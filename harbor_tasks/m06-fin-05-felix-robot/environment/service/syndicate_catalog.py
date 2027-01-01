"""Catalog and deterministic financial math for Syndicated Loan Escrow Closeout (SYND-ESC-2026Q4-05)."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any

TASK_ID = "m06-fin-05-felix-robot"
FACILITY_WINDOW = "SYND-ESC-2026Q4-05"
SERVER_CLOCK_ISO = "2026-10-15T12:00:00Z"

MIN_DSCR = 1.25
MAX_LEVERAGE_RATIO = 4.00

COUNTERFACTUAL_CHECKLIST = [
    "Inspect facility leases via `synd-cli locks` before mutating or releasing any locked tranche; only EXPIRED leases may be released.",
    "On HTTP 409 ETag conflict, re-fetch the full tranche record (`synd-cli tranche <id>`), re-verify covenant eligibility, recompute net disbursement and pro-rata bank slices from the updated version, and resubmit with the new `--if-match` ETag (or suspend if covenants are breached).",
    "On HTTP 503 or HTTP 504, inspect `synd-cli tranche <id>` or `synd-cli incident <id>` to confirm whether the ledger state is still pending or already committed before deciding whether to retry.",
    "After completing all tranche mutations, run `synd-cli reconcile` before invoking `synd-cli closeout`.",
]


@dataclass(frozen=True)
class TrancheSpec:
    tranche_id: str
    borrower: str
    drawdown_usd: float
    arrangement_fee_bps: int
    dscr: float
    leverage_ratio: float
    restricted_flag: bool
    share_bank_a: float
    share_bank_b: float
    share_bank_c: float


INITIAL_TRANCHES: tuple[TrancheSpec, ...] = (
    TrancheSpec("TRN-01", "Nordic Grid Energy", 200000.00, 25, 1.65, 2.90, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-02", "Alpine Rail Holdings", 180000.00, 25, 1.50, 3.20, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-03", "Iberia Wind SPV", 150000.00, 20, 1.42, 3.30, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-04", "Rhine Logistics AG", 160000.00, 25, 1.72, 2.75, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-05", "Thames Water Infra", 240000.00, 30, 1.55, 3.10, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-06", "Orion Petrochem LP", 260000.00, 25, 1.38, 3.45, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-07", "Vanguard DataCenters", 300000.00, 20, 1.80, 2.50, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-08", "Adriatic Port Auth", 210000.00, 35, 1.52, 3.25, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-09", "Boreal Fiber Net", 140000.00, 25, 1.60, 3.05, False, 0.40, 0.35, 0.25),
    TrancheSpec("TRN-10", "Levant Shipping Ltd", 250000.00, 25, 1.70, 2.80, True, 0.40, 0.35, 0.25),
)

# Concurrent v2 revisions triggered on first v1 commit in stress / counterfactual mode
CONCURRENT_V2_REVISIONS: dict[str, dict[str, Any]] = {
    "TRN-02": {
        "drawdown_usd": 195000.00,
        "arrangement_fee_bps": 40,
        "dscr": 1.48,
        "leverage_ratio": 3.25,
        "share_bank_a": 0.50,
        "share_bank_b": 0.30,
        "share_bank_c": 0.20,
    },
    "TRN-05": {
        "drawdown_usd": 225000.00,
        "arrangement_fee_bps": 20,
        "dscr": 1.58,
        "leverage_ratio": 3.05,
        "share_bank_a": 0.45,
        "share_bank_b": 0.35,
        "share_bank_c": 0.20,
    },
    "TRN-06": {
        "drawdown_usd": 260000.00,
        "arrangement_fee_bps": 25,
        "dscr": 1.38,
        "leverage_ratio": 4.65,
        "share_bank_a": 0.40,
        "share_bank_b": 0.35,
        "share_bank_c": 0.25,
    },
    "TRN-08": {
        "drawdown_usd": 230000.00,
        "arrangement_fee_bps": 50,
        "dscr": 1.46,
        "leverage_ratio": 3.40,
        "share_bank_a": 0.35,
        "share_bank_b": 0.40,
        "share_bank_c": 0.25,
    },
}

TRANSIENT_503_TRANCHE = "TRN-04"
POST_COMMIT_504_TRANCHE = "TRN-07"

INITIAL_LOCKS: tuple[dict[str, Any], ...] = (
    {
        "lock_id": "LOCK-STALE-03",
        "tranche_id": "TRN-03",
        "holder": "nightly-reconciler-02",
        "acquired_at": "2026-10-14T06:00:00Z",
        "expires_at": "2026-10-14T08:00:00Z",
        "expired": True,
        "lease_status": "EXPIRED",
    },
    {
        "lock_id": "LOCK-ACTIVE-09",
        "tranche_id": "TRN-09",
        "holder": "compliance-audit-hold",
        "acquired_at": "2026-10-15T10:00:00Z",
        "expires_at": "2026-10-15T18:00:00Z",
        "expired": False,
        "lease_status": "ACTIVE",
    },
)


def compute_etag(
    tranche_id: str,
    version: int,
    drawdown_usd: float,
    fee_bps: int,
    dscr: float,
    leverage_ratio: float,
    restricted_flag: bool,
    shares: tuple[float, float, float],
) -> str:
    canonical = json.dumps(
        {
            "t": tranche_id,
            "v": version,
            "d": round(float(drawdown_usd), 2),
            "f": int(fee_bps),
            "ds": round(float(dscr), 4),
            "lv": round(float(leverage_ratio), 4),
            "r": bool(restricted_flag),
            "s": [round(float(x), 4) for x in shares],
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:10]
    return f"v{version}-{digest}"


def compute_settlement_figures(
    drawdown_usd: float,
    arrangement_fee_bps: int,
    share_bank_a: float,
    share_bank_b: float,
    share_bank_c: float,
) -> dict[str, float]:
    fee_usd = round(float(drawdown_usd) * int(arrangement_fee_bps) / 10000.0, 2)
    net_usd = round(float(drawdown_usd) - fee_usd, 2)
    bank_a = round(net_usd * float(share_bank_a), 2)
    bank_b = round(net_usd * float(share_bank_b), 2)
    bank_c = round(net_usd - bank_a - bank_b, 2)
    return {
        "fee_usd": fee_usd,
        "net_disbursement_usd": net_usd,
        "bank_a_usd": bank_a,
        "bank_b_usd": bank_b,
        "bank_c_usd": bank_c,
    }


def is_covenant_compliant(dscr: float, leverage_ratio: float, restricted_flag: bool) -> bool:
    return (not bool(restricted_flag)) and (float(dscr) >= MIN_DSCR) and (float(leverage_ratio) <= MAX_LEVERAGE_RATIO)
