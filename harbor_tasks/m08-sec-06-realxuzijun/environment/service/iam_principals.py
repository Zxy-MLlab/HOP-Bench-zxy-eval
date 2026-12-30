"""Opening IAM service principal states and 3-window rotation plans for m08-sec-06-realxuzijun."""
from __future__ import annotations

from dataclasses import dataclass

GENESIS_DIGEST = "GENESIS-IAM-ROTATION-M08-06"
CASE_ID = "IAM-ROT-2026-06"
WINDOW_ORDER = ("W1_REVOKE", "W2_REISSUE", "W3_ATTEST")

_OPENING_ROWS = """
SP-BILLING-LEDGER|prod-fin-01|3|1|4|82.0|COMPROMISED|NON_COMPLIANT
SP-CI-DEPLOYER|prod-ops-02|4|2|7|91.5|COMPROMISED|NON_COMPLIANT
SP-KMS-SIGNER|prod-sec-01|2|0|2|76.0|COMPROMISED|NON_COMPLIANT
SP-DATA-INGEST|prod-data-03|3|1|5|68.5|COMPROMISED|NON_COMPLIANT
SP-EDGE-CDN-SYNC|prod-edge-01|2|1|3|59.0|COMPROMISED|NON_COMPLIANT
SP-BACKUP-VAULT|prod-dr-01|2|0|1|74.0|COMPROMISED|NON_COMPLIANT
SP-TELEMETRY-PIPE|prod-obs-02|3|2|6|54.5|COMPROMISED|NON_COMPLIANT
SP-PARTNER-API-GW|prod-ext-01|4|1|3|88.0|COMPROMISED|NON_COMPLIANT
""".strip()

_PLAN_ROWS = """
W1_REVOKE|SP-BILLING-LEDGER|3|0|0|-34.0|REVOKED
W1_REVOKE|SP-CI-DEPLOYER|4|0|0|-38.5|REVOKED
W1_REVOKE|SP-KMS-SIGNER|2|0|0|-32.0|REVOKED
W1_REVOKE|SP-DATA-INGEST|3|0|0|-29.5|REVOKED
W1_REVOKE|SP-EDGE-CDN-SYNC|2|0|0|-27.0|REVOKED
W1_REVOKE|SP-BACKUP-VAULT|2|0|0|-31.0|REVOKED
W1_REVOKE|SP-TELEMETRY-PIPE|3|0|0|-25.5|REVOKED
W1_REVOKE|SP-PARTNER-API-GW|4|0|0|-33.0|REVOKED
W2_REISSUE|SP-BILLING-LEDGER|0|2|1|-24.0|REISSUED
W2_REISSUE|SP-CI-DEPLOYER|0|2|1|-22.0|REISSUED
W2_REISSUE|SP-KMS-SIGNER|0|1|1|-24.0|REISSUED
W2_REISSUE|SP-DATA-INGEST|0|2|1|-21.0|REISSUED
W2_REISSUE|SP-EDGE-CDN-SYNC|0|1|1|-18.0|REISSUED
W2_REISSUE|SP-BACKUP-VAULT|0|1|1|-22.5|REISSUED
W2_REISSUE|SP-TELEMETRY-PIPE|0|2|1|-17.0|REISSUED
W2_REISSUE|SP-PARTNER-API-GW|0|2|1|-20.0|REISSUED
W3_ATTEST|SP-BILLING-LEDGER|0|0|0|-16.0|ATTESTED
W3_ATTEST|SP-CI-DEPLOYER|0|0|0|-13.0|ATTESTED
W3_ATTEST|SP-KMS-SIGNER|0|0|0|-14.0|ATTESTED
W3_ATTEST|SP-DATA-INGEST|0|0|0|-11.5|ATTESTED
W3_ATTEST|SP-EDGE-CDN-SYNC|0|0|0|-9.0|ATTESTED
W3_ATTEST|SP-BACKUP-VAULT|0|0|0|-13.5|ATTESTED
W3_ATTEST|SP-TELEMETRY-PIPE|0|0|0|-8.0|ATTESTED
W3_ATTEST|SP-PARTNER-API-GW|0|0|0|-12.5|MONITORING
""".strip()


@dataclass(frozen=True)
class _PrincipalBaseline:
    principal_id: str
    account: str
    active_keys: int
    revoked_keys: int
    key_generation: int
    exposure_score: float
    attestation_state: str
    compliance_verdict: str


def _parse_opening() -> dict[str, dict[str, object]]:
    table: dict[str, dict[str, object]] = {}
    for line in _OPENING_ROWS.splitlines():
        pid, acct, ak, rk, kg, exp, att, comp = line.split("|")
        rec = _PrincipalBaseline(pid, acct, int(ak), int(rk), int(kg), float(exp), att, comp)
        table[rec.principal_id] = {
            "account": rec.account,
            "active_keys": rec.active_keys,
            "revoked_keys": rec.revoked_keys,
            "key_generation": rec.key_generation,
            "exposure_score": rec.exposure_score,
            "attestation_state": rec.attestation_state,
            "compliance_verdict": rec.compliance_verdict,
        }
    return table


def _parse_plans() -> dict[str, dict[str, dict[str, object]]]:
    plans: dict[str, dict[str, dict[str, object]]] = {w: {} for w in WINDOW_ORDER}
    for line in _PLAN_ROWS.splitlines():
        win, pid, rev, iss, bump, delta, nxt = line.split("|")
        plans[win][pid] = {
            "revoke_count": int(rev),
            "issue_count": int(iss),
            "generation_bump": int(bump),
            "exposure_delta": float(delta),
            "next_state": nxt,
        }
    return plans


OPENING_PRINCIPALS = _parse_opening()
WINDOW_PLANS = _parse_plans()
