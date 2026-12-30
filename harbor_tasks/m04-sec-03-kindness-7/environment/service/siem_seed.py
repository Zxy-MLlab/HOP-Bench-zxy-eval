"""Seed data and quarterly directives for m04-sec-03-kindness-7."""
from __future__ import annotations

POLICY = {
    "suppression_cap": 12,
    "excess_penalty": 15,
    "quarters": ["Q1", "Q2", "Q3", "Q4"],
}

TENANTS = [
    {
        "tenant_id": "TEN-01",
        "cluster": "core-banking",
        "suppressed_rules": 14,
        "rule_weight": 6
    },
    {
        "tenant_id": "TEN-02",
        "cluster": "payment-switch",
        "suppressed_rules": 11,
        "rule_weight": 8
    },
    {
        "tenant_id": "TEN-03",
        "cluster": "identity-vault",
        "suppressed_rules": 9,
        "rule_weight": 9
    },
    {
        "tenant_id": "TEN-04",
        "cluster": "trading-engine",
        "suppressed_rules": 16,
        "rule_weight": 7
    },
    {
        "tenant_id": "TEN-05",
        "cluster": "cloud-edge",
        "suppressed_rules": 13,
        "rule_weight": 5
    },
    {
        "tenant_id": "TEN-06",
        "cluster": "legacy-mainframe",
        "suppressed_rules": 18,
        "rule_weight": 4
    },
    {
        "tenant_id": "TEN-07",
        "cluster": "data-lake",
        "suppressed_rules": 10,
        "rule_weight": 6
    },
    {
        "tenant_id": "TEN-08",
        "cluster": "partner-gateway",
        "suppressed_rules": 15,
        "rule_weight": 5
    }
]

DIRECTIVES = {
    "Q1": {
        "tag": "BINDING_SUPPRESSION_DIRECTIVE",
        "directive_id": "SIEM-DIR-Q1-201",
        "quarter": "Q1",
        "tenant_id": "TEN-02",
        "action": "ADD_SUPPRESSION",
        "delta_rules": 4,
        "reason": "Temporary card-network maintenance required 4 additional suppression rules.",
    },
    "Q2": {
        "tag": "BINDING_SUPPRESSION_DIRECTIVE",
        "directive_id": "SIEM-DIR-Q2-408",
        "quarter": "Q2",
        "tenant_id": "TEN-05",
        "action": "REVOKE_SUPPRESSION",
        "delta_rules": -3,
        "reason": "Retired 3 noisy WAF false-positive suppressions after signature tuning.",
    },
    "Q3": {
        "tag": "BINDING_SUPPRESSION_DIRECTIVE",
        "directive_id": "SIEM-DIR-Q3-612",
        "quarter": "Q3",
        "tenant_id": "TEN-06",
        "action": "TENANT_OFFBOARDED",
        "reason": "Legacy mainframe SIEM collector decommissioned and excluded from active exposure.",
    },
    "Q4": {
        "tag": "BINDING_SUPPRESSION_DIRECTIVE",
        "directive_id": "SIEM-DIR-Q4-899",
        "quarter": "Q4",
        "tenant_id": "TEN-01",
        "action": "ESCALATE_WEIGHT",
        "delta_weight": 2,
        "reason": "Core banking PCI scope expansion elevated rule_weight by +2.",
    },
}

SEAL_TOKEN = "SIEM-SUPP-M04-03"
