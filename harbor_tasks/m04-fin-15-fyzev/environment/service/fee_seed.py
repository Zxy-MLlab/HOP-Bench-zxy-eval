"""Columnar tuple seed definition for syndicate loan fee-split service (m04-fin-15-fyzev)."""
from __future__ import annotations

from typing import Any

SEAL = "SYN-FEE-SETTLE-M04-15"
QUARTERS = ("Q1", "Q2", "Q3", "Q4")

_COL_TRANCHE_ID = (
    "SYN-01",
    "SYN-02",
    "SYN-03",
    "SYN-04",
    "SYN-05",
    "SYN-06",
    "SYN-07",
    "SYN-08",
)
_COL_BORROWER = (
    "Apex Grid Holdings",
    "Borealis Freight Corp",
    "Caspian Metals PLC",
    "Delphic Fiber Partners",
    "Echelon Solar Trust",
    "Falcor Maritime Ltd",
    "Granite Rail Ventures",
    "Helios Data Centers",
)
_COL_COMMITMENT_M = (160, 120, 140, 100, 130, 180, 110, 200)
_COL_ARRANGEMENT_BPS = (40, 44, 50, 35, 40, 30, 45, 25)
_COL_LEAD_SHARE_PCT = (50, 60, 40, 50, 50, 60, 50, 40)

_SCHEDULE_PAIRS = (
    ("bps_multiplier_usd", 100),
    ("rebate_threshold_m", 150),
    ("underwriting_rebate_usd", 12000),
)

_CLAWBACK_PAIRS = (
    ("clawback_rate_pct", 25),
    ("prepayment_window_days", 90),
)

_DIRECTIVE_COLUMNS = (
    ("Q1", "SYN-02", "FEE_STEP_UP", ("delta_bps", 6),
     "Market-flex clause invoked on SYN-02; increase arrangement fee by +6 bps (44 -> 50 bps)."),
    ("Q2", "SYN-05", "COMMITMENT_UPSIZE", ("delta_commitment_m", 30),
     "Accordion facility exercised on SYN-05 (+30M USD, 130 -> 160M), crossing the 150M underwriting rebate threshold."),
    ("Q3", "SYN-07", "TRANCHE_WITHDRAWN", None,
     "Acquisition closing lapsed for SYN-07; tranche withdrawn from settled syndicate fee pool."),
    ("Q4", "SYN-03", "CLAWBACK_ASSESSMENT", None,
     "SYN-03 refinanced within 90-day prepayment window; apply 25% lead-arranger fee clawback."),
)


def materialize_tranche_rows() -> list[tuple[str, str, int, int, int]]:
    return list(
        zip(
            _COL_TRANCHE_ID,
            _COL_BORROWER,
            _COL_COMMITMENT_M,
            _COL_ARRANGEMENT_BPS,
            _COL_LEAD_SHARE_PCT,
        )
    )


def materialize_directives() -> dict[str, dict[str, Any]]:
    built: dict[str, dict[str, Any]] = {}
    for quarter, tranche_id, action, extra_kv, detail in _DIRECTIVE_COLUMNS:
        payload: dict[str, Any] = {
            "event_class": "SYNDICATE_FEE_DIRECTIVE",
            "quarter": quarter,
            "tranche_id": tranche_id,
            "action": action,
            "detail": detail,
        }
        if extra_kv is not None:
            payload[extra_kv[0]] = extra_kv[1]
        built[quarter] = payload
    return built


TRANCHES: list[dict[str, Any]] = [
    {
        "tranche_id": tid,
        "borrower": bor,
        "commitment_m": comm,
        "arrangement_bps": bps,
        "lead_share_pct": share,
    }
    for tid, bor, comm, bps, share in materialize_tranche_rows()
]
FEE_SCHEDULE: dict[str, int] = dict(_SCHEDULE_PAIRS)
CLAWBACK_RULES: dict[str, int] = dict(_CLAWBACK_PAIRS)
DIRECTIVES: dict[str, dict[str, Any]] = materialize_directives()
