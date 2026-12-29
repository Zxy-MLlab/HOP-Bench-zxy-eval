"""Seed data and release directives for m04-sec-09-dhtaaa123."""
from __future__ import annotations

CHARTER = {
    "transitive_weight": 4,
    "releases": ["R1", "R2", "R3", "R4"],
}

PRODUCTS = [
    {
        "product_id": "PRD-01",
        "name": "EdgeProxy",
        "copyleft_deps": 7,
        "risk_multiplier": 6,
        "unverified_transitive": 12
    },
    {
        "product_id": "PRD-02",
        "name": "BillingCore",
        "copyleft_deps": 5,
        "risk_multiplier": 8,
        "unverified_transitive": 9
    },
    {
        "product_id": "PRD-03",
        "name": "TelemetryAgent",
        "copyleft_deps": 6,
        "risk_multiplier": 5,
        "unverified_transitive": 14
    },
    {
        "product_id": "PRD-04",
        "name": "AuthBroker",
        "copyleft_deps": 4,
        "risk_multiplier": 9,
        "unverified_transitive": 6
    },
    {
        "product_id": "PRD-05",
        "name": "SearchIndexer",
        "copyleft_deps": 8,
        "risk_multiplier": 5,
        "unverified_transitive": 15
    },
    {
        "product_id": "PRD-06",
        "name": "MobileSDK",
        "copyleft_deps": 9,
        "risk_multiplier": 4,
        "unverified_transitive": 11
    },
    {
        "product_id": "PRD-07",
        "name": "LegacyConnector",
        "copyleft_deps": 13,
        "risk_multiplier": 7,
        "unverified_transitive": 19
    },
    {
        "product_id": "PRD-08",
        "name": "WorkflowRunner",
        "copyleft_deps": 5,
        "risk_multiplier": 6,
        "unverified_transitive": 8
    }
]

DIRECTIVES = {
    "R1": {
        "tag": "SBOM_DRIFT_DIRECTIVE",
        "directive_id": "SBOM-DIR-R1-118",
        "release": "R1",
        "product_id": "PRD-03",
        "action": "COPYLEFT_INTRODUCED",
        "delta_copyleft": 4,
        "note": "TelemetryAgent v4.2 bundled 4 new AGPLv3 compression libraries.",
    },
    "R2": {
        "tag": "SBOM_DRIFT_DIRECTIVE",
        "directive_id": "SBOM-DIR-R2-247",
        "release": "R2",
        "product_id": "PRD-05",
        "action": "TRANSITIVE_RESOLVED",
        "delta_transitive": -5,
        "note": "SearchIndexer vendoring audit cleared 5 unverified transitive crates.",
    },
    "R3": {
        "tag": "SBOM_DRIFT_DIRECTIVE",
        "directive_id": "SBOM-DIR-R3-391",
        "release": "R3",
        "product_id": "PRD-07",
        "action": "PRODUCT_SUNSET",
        "note": "LegacyConnector reached EOL and is removed from active license-drift totals.",
    },
    "R4": {
        "tag": "SBOM_DRIFT_DIRECTIVE",
        "directive_id": "SBOM-DIR-R4-564",
        "release": "R4",
        "product_id": "PRD-01",
        "action": "LICENSE_RECLASSIFIED",
        "delta_multiplier": 3,
        "note": "EdgeProxy external distribution triggered +3 risk_multiplier reclassification.",
    },
}

LEDGER_SEAL = "SBOM-DRIFT-M04-09"
