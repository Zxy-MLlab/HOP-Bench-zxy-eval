"""CSV-backed shareholder registry and DRIP configuration for m06-fin-04-felix-robot."""
from __future__ import annotations

import csv
import io
from typing import Any, NamedTuple


class DripSettings(NamedTuple):
    ticker: str
    nav_usd: float
    attestation: str
    pre_commit_503_account: str
    post_commit_504_account: str


SETTINGS = DripSettings(
    ticker="ACME",
    nav_usd=50.0,
    attestation="DRIP-ATT-Q4-9017",
    pre_commit_503_account="SH-404",
    post_commit_504_account="SH-407",
)

_HOLDERS_CSV = """account_id,holder_name,dividend_usd,status
SH-401,Vanguard Custody A,1250.0,ELIGIBLE
SH-402,Meridian Endowment,3125.0,ELIGIBLE
SH-403,Horizon Family Trust,875.0,TAX_HOLD
SH-404,Solstice Pension Pool,2400.0,ELIGIBLE
SH-405,Crestview Capital LLC,1650.0,ELIGIBLE
SH-406,Northstar Mutual,950.0,TAX_HOLD
SH-407,Redwoods Retirement,2750.0,ELIGIBLE
SH-408,Alpine Advisors LP,1825.0,ELIGIBLE
"""


def load_holders(csv_text: str = _HOLDERS_CSV) -> list[dict[str, Any]]:
    parsed: list[dict[str, Any]] = []
    for row in csv.DictReader(io.StringIO(csv_text.strip())):
        parsed.append(
            {
                "account_id": row["account_id"],
                "holder_name": row["holder_name"],
                "dividend_usd": float(row["dividend_usd"]),
                "status": row["status"],
            }
        )
    return parsed


TICKER = SETTINGS.ticker
NAV_USD = SETTINGS.nav_usd
ATTESTATION = SETTINGS.attestation
PRE_COMMIT_503_ACCOUNT = SETTINGS.pre_commit_503_account
POST_COMMIT_504_ACCOUNT = SETTINGS.post_commit_504_account
HOLDERS = load_holders()
