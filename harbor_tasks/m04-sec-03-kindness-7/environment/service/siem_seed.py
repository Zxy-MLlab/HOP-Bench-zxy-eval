"""Typed seed catalog and quarterly directives for m04-sec-03-kindness-7."""
from __future__ import annotations

from typing import Any, TypedDict


class TenantEntry(TypedDict):
    tenant_id: str
    cluster: str
    suppressed_rules: int
    rule_weight: int


class PolicyConfig(TypedDict):
    suppression_cap: int
    excess_penalty: int
    quarters: list[str]


class SiemCatalogBuilder:
    SEAL_TOKEN = "SIEM-SUPP-M04-03"
    QUARTERS = ("Q1", "Q2", "Q3", "Q4")

    def build_policy(self) -> PolicyConfig:
        return {
            "suppression_cap": 12,
            "excess_penalty": 15,
            "quarters": list(self.QUARTERS),
        }

    def build_tenants(self) -> list[TenantEntry]:
        raw = [
            ("TEN-01", "core-banking", 14, 6),
            ("TEN-02", "payment-switch", 11, 8),
            ("TEN-03", "identity-vault", 9, 9),
            ("TEN-04", "trading-engine", 16, 7),
            ("TEN-05", "cloud-edge", 13, 5),
            ("TEN-06", "legacy-mainframe", 18, 4),
            ("TEN-07", "data-lake", 10, 6),
            ("TEN-08", "partner-gateway", 15, 5),
        ]
        result: list[TenantEntry] = []
        for tenant_id, cluster, suppressed_rules, rule_weight in raw:
            result.append(
                {
                    "tenant_id": tenant_id,
                    "cluster": cluster,
                    "suppressed_rules": suppressed_rules,
                    "rule_weight": rule_weight,
                }
            )
        return result

    def build_directives(self) -> dict[str, dict[str, Any]]:
        specs = [
            (
                "Q1",
                "SIEM-DIR-Q1-201",
                "TEN-02",
                "ADD_SUPPRESSION",
                {"delta_rules": 4},
                "Temporary card-network maintenance required 4 additional suppression rules.",
            ),
            (
                "Q2",
                "SIEM-DIR-Q2-408",
                "TEN-05",
                "REVOKE_SUPPRESSION",
                {"delta_rules": -3},
                "Retired 3 noisy WAF false-positive suppressions after signature tuning.",
            ),
            (
                "Q3",
                "SIEM-DIR-Q3-612",
                "TEN-06",
                "TENANT_OFFBOARDED",
                {},
                "Legacy mainframe SIEM collector decommissioned and excluded from active exposure.",
            ),
            (
                "Q4",
                "SIEM-DIR-Q4-899",
                "TEN-01",
                "ESCALATE_WEIGHT",
                {"delta_weight": 2},
                "Core banking PCI scope expansion elevated rule_weight by +2.",
            ),
        ]
        out: dict[str, dict[str, Any]] = {}
        for quarter, did, tid, action, extras, reason in specs:
            entry: dict[str, Any] = {
                "tag": "BINDING_SUPPRESSION_DIRECTIVE",
                "directive_id": did,
                "quarter": quarter,
                "tenant_id": tid,
                "action": action,
                "reason": reason,
            }
            entry.update(extras)
            out[quarter] = entry
        return out


_BUILDER = SiemCatalogBuilder()
POLICY = _BUILDER.build_policy()
TENANTS = _BUILDER.build_tenants()
DIRECTIVES = _BUILDER.build_directives()
SEAL_TOKEN = _BUILDER.SEAL_TOKEN
