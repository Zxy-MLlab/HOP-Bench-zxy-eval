"""Equity lending pool tables and binding cycle rerate specifications (m04-fin-11-lh)."""
from __future__ import annotations

from typing import Iterator

STAGE_TOKEN = "SL-STG-9034"
SEAL = "PB-SL-REBATE-M04-11"
CYCLE_SEQUENCE = ("C1", "C2", "C3", "C4")

_POOL_ROWS: tuple[tuple[str, str, int, int], ...] = (
    ("SLP-11", "Semiconductors", 80, 36),
    ("SLP-12", "Biotech", 60, 52),
    ("SLP-13", "CloudSaaS", 100, 28),
    ("SLP-14", "FinTech", 50, 44),
    ("SLP-15", "CleanEnergy", 70, 60),
    ("SLP-16", "Industrials", 90, 20),
    ("SLP-17", "MedTech", 40, 48),
    ("SLP-18", "ConsumerDisc", 65, 32),
)

_DIRECTIVE_SPEC: tuple[tuple[str, str, str, str | None, int | None, str], ...] = (
    (
        "C1",
        "SLP-12",
        "SPECIAL_RERATE",
        "delta_bps",
        -12,
        "Biotech borrow tightness pushed SLP-12 into hard-to-borrow; rebate drops -12 bps (52 -> 40 bps).",
    ),
    (
        "C2",
        "SLP-13",
        "COLLATERAL_RECALL",
        "delta_collateral_m",
        -20,
        "Beneficial owner recalled 20M USD of CloudSaaS collateral from SLP-13 (100 -> 80M).",
    ),
    (
        "C3",
        "SLP-15",
        "POOL_SUSPEND",
        None,
        None,
        "Mandatory corporate-action tender suspended SLP-15; exclude from settled rebate payout.",
    ),
    (
        "C4",
        "SLP-18",
        "REBATE_BUMP",
        "delta_bps",
        8,
        "General-collateral funding eased on ConsumerDisc; SLP-18 rebate increased +8 bps (32 -> 40 bps).",
    ),
)


def iter_pool_specs() -> Iterator[tuple[str, str, int, int]]:
    for row in _POOL_ROWS:
        yield row


def build_directive_index() -> dict[str, dict]:
    index: dict[str, dict] = {}
    for cycle, pool_id, kind, field_name, delta, detail in _DIRECTIVE_SPEC:
        entry: dict = {
            "marker": "PB_BINDING_RERATE",
            "cycle": cycle,
            "pool_id": pool_id,
            "kind": kind,
            "detail": detail,
        }
        if field_name is not None and delta is not None:
            entry[field_name] = delta
        index[cycle] = entry
    return index


POOLS = [
    {"pool_id": pid, "sector": sec, "collateral_m": col, "rebate_bps": bps}
    for pid, sec, col, bps in iter_pool_specs()
]
CYCLE_DIRECTIVES = build_directive_index()
