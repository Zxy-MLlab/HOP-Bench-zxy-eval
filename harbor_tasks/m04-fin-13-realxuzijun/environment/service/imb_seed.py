"""collections.namedtuple seed catalog for clearinghouse margin buffers (m04-fin-13-realxuzijun)."""
from __future__ import annotations

from collections import namedtuple
from typing import Any

AccountSpec = namedtuple(
    "AccountSpec",
    ["account_id", "tier", "initial_margin_k", "posted_collateral_k", "asset_class"],
)
HaircutSpec = namedtuple("HaircutSpec", ["asset_class", "pct"])
DirectiveSpec = namedtuple(
    "DirectiveSpec",
    ["window", "account_id", "event", "delta_key", "delta_amount", "detail"],
)
ClearingMeta = namedtuple("ClearingMeta", ["check_id", "seal", "windows"])

META = ClearingMeta(
    check_id="IMB-CHK-9036",
    seal="CCP-IMB-M04-13",
    windows=("W1", "W2", "W3", "W4"),
)

ACCOUNT_SPECS = (
    AccountSpec("CLR-801", "Tier1", 12000, 15000, "UST"),
    AccountSpec("CLR-802", "Tier1", 9000, 11000, "CORP"),
    AccountSpec("CLR-803", "Tier2", 8000, 10000, "EQUITY"),
    AccountSpec("CLR-804", "Tier1", 14000, 16000, "UST"),
    AccountSpec("CLR-805", "Tier2", 7000, 9000, "CORP"),
    AccountSpec("CLR-806", "Tier2", 6500, 8000, "EQUITY"),
    AccountSpec("CLR-807", "Tier1", 11000, 13000, "UST"),
    AccountSpec("CLR-808", "Tier2", 5500, 7000, "CORP"),
)

HAIRCUT_SPECS = (
    HaircutSpec("UST", 2),
    HaircutSpec("CORP", 8),
    HaircutSpec("EQUITY", 15),
)

DIRECTIVE_SPECS = (
    DirectiveSpec(
        "W1",
        "CLR-801",
        "IM_ADDON",
        "delta_im_k",
        1500,
        "Treasury futures volatility spike added +1500k initial margin add-on to CLR-801 (12000 -> 13500k).",
    ),
    DirectiveSpec(
        "W2",
        "CLR-803",
        "COLLATERAL_TOPUP",
        "delta_collateral_k",
        2000,
        "Member CLR-803 wired +2000k additional equity collateral (10000 -> 12000k).",
    ),
    DirectiveSpec(
        "W3",
        "CLR-806",
        "DEFAULT_LIQUIDATION",
        None,
        None,
        "CLR-806 failed variation-margin settlement and entered default waterfall; exclude from active buffer.",
    ),
    DirectiveSpec(
        "W4",
        "CLR-805",
        "IM_ADDON",
        "delta_im_k",
        1800,
        "Late-session credit spread shock added +1800k initial margin add-on to CLR-805 (7000 -> 8800k, creating shortfall).",
    ),
)


def expand_directive(spec: DirectiveSpec) -> dict[str, Any]:
    record: dict[str, Any] = {
        "signal": "CLEARING_BINDING_CALL",
        "window": spec.window,
        "account_id": spec.account_id,
        "event": spec.event,
        "detail": spec.detail,
    }
    if spec.delta_key is not None:
        record[spec.delta_key] = spec.delta_amount
    return record


CHECK_ID: str = META.check_id
SEAL: str = META.seal
WINDOWS: tuple[str, ...] = META.windows
ACCOUNTS: list[dict[str, Any]] = [item._asdict() for item in ACCOUNT_SPECS]
HAIRCUTS: dict[str, int] = {h.asset_class: h.pct for h in HAIRCUT_SPECS}
WINDOW_DIRECTIVES: dict[str, dict[str, Any]] = {d.window: expand_directive(d) for d in DIRECTIVE_SPECS}
