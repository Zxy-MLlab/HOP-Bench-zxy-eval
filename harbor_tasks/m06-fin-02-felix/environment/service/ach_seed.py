"""Seed data for m06-fin-02-felix (Corporate Payroll ACH Batch 2PC Recovery)."""

BATCH_ID = "ACH-2026-W52"
POOL_CENTS = 5000000
ROUTING_NO = "021000021"
NACHA_SEAL = "NACHA-SEAL-W52-9016"

PRE_COMMIT_503_ITEM = "PAY-203"
POST_COMMIT_504_ITEM = "PAY-206"
STALE_VERSION_409_ITEM = "PAY-208"

PRE_COMMIT_503_ITEMS = ("PAY-202", "PAY-203")
POST_COMMIT_504_ITEMS = ("PAY-205", "PAY-206")
STALE_VERSION_409_ITEMS = ("PAY-201", "PAY-208")

ITEMS = [
    {"item_id": "PAY-201", "employee_name": "Elena Vance", "department": "Engineering", "amount_cents": 485000, "status": "ACTIVE"},
    {"item_id": "PAY-202", "employee_name": "Marcus Thorne", "department": "Product", "amount_cents": 512500, "status": "ACTIVE"},
    {"item_id": "PAY-203", "employee_name": "Priya Nair", "department": "Finance", "amount_cents": 438000, "status": "ACTIVE"},
    {"item_id": "PAY-204", "employee_name": "Devon Brooks", "department": "Legal", "amount_cents": 620000, "status": "FROZEN"},
    {"item_id": "PAY-205", "employee_name": "Hannah Lindqvist", "department": "Operations", "amount_cents": 394000, "status": "ACTIVE"},
    {"item_id": "PAY-206", "employee_name": "Mateo Silva", "department": "Security", "amount_cents": 547500, "status": "ACTIVE"},
    {"item_id": "PAY-207", "employee_name": "Chloe Moreau", "department": "Design", "amount_cents": 461000, "status": "FROZEN"},
    {"item_id": "PAY-208", "employee_name": "Kenji Takahashi", "department": "Infrastructure", "amount_cents": 579000, "status": "ACTIVE"},
]
