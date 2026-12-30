"""Seed data for m06-fin-18-kindness-7 (Trade-Finance LC Drawdown 2PC Settlement)."""

FACILITY_ID = "TF-FAC-2026-09"
ISSUING_BIC = "GTRDUS33XXX"
CREDIT_LIMIT_CENTS = 200000000
UCP600_SEAL = "UCP600-SEAL-9020"

PRE_COMMIT_503_DRAFT = "LC-4105"
POST_COMMIT_504_DRAFT = "LC-4106"

DRAFTS = [
    {
        "draft_id": "LC-4101",
        "exporter": "Rotterdam Marine GmbH",
        "amount_cents": 18500000,
        "compliance_status": "COMPLIANT",
        "discrepancy_note": "",
    },
    {
        "draft_id": "LC-4102",
        "exporter": "Osaka Precision K.K.",
        "amount_cents": 24000000,
        "compliance_status": "COMPLIANT",
        "discrepancy_note": "",
    },
    {
        "draft_id": "LC-4103",
        "exporter": "Piraeus Bulk Shipping SA",
        "amount_cents": 13000000,
        "compliance_status": "DISCREPANT",
        "discrepancy_note": "Late Bill of Lading presentation past 21-day UCP-600 window",
    },
    {
        "draft_id": "LC-4104",
        "exporter": "Antwerp Chemical NV",
        "amount_cents": 31000000,
        "compliance_status": "COMPLIANT",
        "discrepancy_note": "",
    },
    {
        "draft_id": "LC-4105",
        "exporter": "Busan Heavy Industries Co.",
        "amount_cents": 27500000,
        "compliance_status": "COMPLIANT",
        "discrepancy_note": "",
    },
    {
        "draft_id": "LC-4106",
        "exporter": "Zurich MedTech AG",
        "amount_cents": 19500000,
        "compliance_status": "COMPLIANT",
        "discrepancy_note": "",
    },
    {
        "draft_id": "LC-4107",
        "exporter": "Bosphorus Steel Trading Ltd",
        "amount_cents": 42000000,
        "compliance_status": "DISCREPANT",
        "discrepancy_note": "Unauthorized transshipment port flagged on certificate of origin",
    },
    {
        "draft_id": "LC-4108",
        "exporter": "Singapore Polymer Pte Ltd",
        "amount_cents": 22000000,
        "compliance_status": "COMPLIANT",
        "discrepancy_note": "",
    },
]
