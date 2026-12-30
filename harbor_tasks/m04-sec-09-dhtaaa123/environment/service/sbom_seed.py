"""SBOM product inventory and StrEnum release directive catalog for m04-sec-09-dhtaaa123."""
from __future__ import annotations

import enum
from typing import Any


class DriftAction(enum.StrEnum):
    COPYLEFT_INTRODUCED = "COPYLEFT_INTRODUCED"
    TRANSITIVE_RESOLVED = "TRANSITIVE_RESOLVED"
    PRODUCT_SUNSET = "PRODUCT_SUNSET"
    LICENSE_RECLASSIFIED = "LICENSE_RECLASSIFIED"


LEDGER_SEAL = "SBOM-DRIFT-M04-09"


def load_charter() -> dict[str, Any]:
    return {
        "transitive_weight": 4,
        "releases": ["R1", "R2", "R3", "R4"],
    }


def load_products() -> list[dict[str, Any]]:
    columns = ("product_id", "name", "copyleft_deps", "risk_multiplier", "unverified_transitive")
    matrix = (
        ("PRD-01", "EdgeProxy", 7, 6, 12),
        ("PRD-02", "BillingCore", 5, 8, 9),
        ("PRD-03", "TelemetryAgent", 6, 5, 14),
        ("PRD-04", "AuthBroker", 4, 9, 6),
        ("PRD-05", "SearchIndexer", 8, 5, 15),
        ("PRD-06", "MobileSDK", 9, 4, 11),
        ("PRD-07", "LegacyConnector", 13, 7, 19),
        ("PRD-08", "WorkflowRunner", 5, 6, 8),
    )
    return [dict(zip(columns, values)) for values in matrix]


def _make_directive(
    release: str,
    directive_id: str,
    product_id: str,
    action: DriftAction,
    note: str,
    **delta: int,
) -> dict[str, Any]:
    record: dict[str, Any] = {
        "tag": "SBOM_DRIFT_DIRECTIVE",
        "directive_id": directive_id,
        "release": release,
        "product_id": product_id,
        "action": str(action),
        "note": note,
    }
    record.update(delta)
    return record


def load_directives() -> dict[str, dict[str, Any]]:
    items = (
        _make_directive(
            "R1",
            "SBOM-DIR-R1-118",
            "PRD-03",
            DriftAction.COPYLEFT_INTRODUCED,
            "TelemetryAgent v4.2 bundled 4 new AGPLv3 compression libraries.",
            delta_copyleft=4,
        ),
        _make_directive(
            "R2",
            "SBOM-DIR-R2-247",
            "PRD-05",
            DriftAction.TRANSITIVE_RESOLVED,
            "SearchIndexer vendoring audit cleared 5 unverified transitive crates.",
            delta_transitive=-5,
        ),
        _make_directive(
            "R3",
            "SBOM-DIR-R3-391",
            "PRD-07",
            DriftAction.PRODUCT_SUNSET,
            "LegacyConnector reached EOL and is removed from active license-drift totals.",
        ),
        _make_directive(
            "R4",
            "SBOM-DIR-R4-564",
            "PRD-01",
            DriftAction.LICENSE_RECLASSIFIED,
            "EdgeProxy external distribution triggered +3 risk_multiplier reclassification.",
            delta_multiplier=3,
        ),
    )
    return {entry["release"]: entry for entry in items}


CHARTER = load_charter()
PRODUCTS = load_products()
DIRECTIVES = load_directives()
