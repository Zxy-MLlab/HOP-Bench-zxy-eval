"""Scoped bearer token policy and wash-sale restriction helpers for m03-fin-23-lh."""
from __future__ import annotations

import hashlib
from typing import NamedTuple


class TaxLot(NamedTuple):
    lot_id: str
    val: int


ALLOWED_SCOPE = "taxlot:write:scoped"
LOCAL_DENIED = ["LOT-02", "LOT-05"]
CLOSE_TOKEN = "TAX-HARV-23"

LOTS: tuple[TaxLot, ...] = (
    TaxLot("LOT-01", 12400),
    TaxLot("LOT-02", 8900),
    TaxLot("LOT-03", 31500),
    TaxLot("LOT-04", 19200),
    TaxLot("LOT-05", 14700),
    TaxLot("LOT-06", 22800),
)

ITEMS = [{"id": lot.lot_id, "val": lot.val} for lot in LOTS]
DENIED_IDS = frozenset(LOCAL_DENIED)
LOT_INDEX = {lot.lot_id: lot for lot in LOTS}


def is_scope_permitted(requested: str) -> bool:
    return "*" not in requested and requested == ALLOWED_SCOPE


def mint_scoped_token(scope: str) -> str:
    digest = hashlib.sha256(f"m03-fin-23-lh:{scope}".encode("utf-8")).hexdigest()[:14]
    return f"B-{digest}"


def is_washsale_restricted(lot_id: str) -> bool:
    return lot_id in DENIED_IDS
