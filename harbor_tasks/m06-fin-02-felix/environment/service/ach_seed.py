"""Seed data for m06-fin-02-felix (Corporate Payroll ACH Batch 2PC Recovery)."""
from __future__ import annotations

BATCH_ID = "ACH-2026-W52"
POOL_CENTS = 10000000
ROUTING_NO = "021000021"
NACHA_SEAL = "NACHA-SEAL-W52-9016"
MAX_SHIFT_CALLS = 100

# Pre-commit 503 rollback counts: PAY-202 requires 2 consecutive retries (3rd attempt succeeds).
PRE_COMMIT_503_COUNTS: dict[str, int] = {
    "PAY-202": 2,
    "PAY-211": 1,
}
PRE_COMMIT_503_ITEMS = tuple(PRE_COMMIT_503_COUNTS.keys())
POST_COMMIT_504_ITEMS = ("PAY-205", "PAY-213")
ORPHAN_HOLD_ITEMS = ("PAY-206", "PAY-212")
STALE_VERSION_409_ITEMS = ("PAY-201", "PAY-208")
LOCKED_423_ITEMS = ("PAY-203", "PAY-209")

# Background payroll amendments applied when a concurrent 409 conflict fires.
VERSION_409_AMENDMENTS: dict[str, dict] = {
    "PAY-201": {
        "version": 2,
        "etag": "v2",
        "tax_withholding_bps": 2400,
        "benefit_deduction_cents": 25000,
        "revision_note": "mid_cycle_w4_and_401k_update",
    },
    "PAY-208": {
        "version": 2,
        "etag": "v2",
        "tax_withholding_bps": 2600,
        "benefit_deduction_cents": 21000,
        "revision_note": "state_tax_bracket_adjustment",
    },
}

# Pre-existing locks seeded in Stress mode (expired crash locks + 1 active unrelated batch lock).
INITIAL_LOCKS: list[dict] = [
    {
        "lock_id": "LOCK-SHIFT51-PAY-203",
        "item_id": "PAY-203",
        "batch_id": BATCH_ID,
        "holder": "crashed-worker-shift-51",
        "state": "EXPIRED_CRASH_LOCK",
    },
    {
        "lock_id": "LOCK-SHIFT51-PAY-209",
        "item_id": "PAY-209",
        "batch_id": BATCH_ID,
        "holder": "crashed-worker-shift-51",
        "state": "EXPIRED_CRASH_LOCK",
    },
    {
        "lock_id": "LOCK-W53-AUDIT-01",
        "item_id": "PAY-999",
        "batch_id": "ACH-2026-W53",
        "holder": "treasury-auditor-live",
        "state": "ACTIVE_LOCK",
    },
]

# Live post-handover treasury bulletins overriding the static Shift 51 handover manifest.
BULLETINS: list[dict] = [
    {
        "bulletin_id": "BUL-W52-01",
        "item_id": "PAY-207",
        "field": "status",
        "change": "ACTIVE -> FROZEN",
        "reason": "Garnishment compliance hold issued after Shift 51 snapshot.",
    },
    {
        "bulletin_id": "BUL-W52-02",
        "item_id": "PAY-203",
        "field": "tax_withholding_bps",
        "change": "2100 -> 2300",
        "reason": "Updated federal withholding bracket applied in live roster.",
    },
    {
        "bulletin_id": "BUL-W52-03",
        "item_id": "PAY-210",
        "field": "benefit_deduction_cents",
        "change": "12000 -> 18400",
        "reason": "Year-end supplemental benefit deduction applied in live roster.",
    },
]


def compute_net_cents(gross_cents: int, tax_withholding_bps: int, benefit_deduction_cents: int) -> int:
    tax_cents = (int(gross_cents) * int(tax_withholding_bps)) // 10000
    return int(gross_cents) - tax_cents - int(benefit_deduction_cents)


ITEMS: list[dict] = [
    {
        "item_id": "PAY-201",
        "employee_name": "Elena Vance",
        "department": "Engineering",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 650000,
        "tax_withholding_bps": 2200,
        "benefit_deduction_cents": 22000,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-202",
        "employee_name": "Marcus Thorne",
        "department": "Product",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 700000,
        "tax_withholding_bps": 2400,
        "benefit_deduction_cents": 19500,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-203",
        "employee_name": "Priya Nair",
        "department": "Finance",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 600000,
        "tax_withholding_bps": 2300,
        "benefit_deduction_cents": 24000,
        "version": 1,
        "etag": "v1",
        "revision_note": "post_handover_tax_update",
    },
    {
        "item_id": "PAY-204",
        "employee_name": "Devon Brooks",
        "department": "Legal",
        "sec_code": "PPD",
        "status": "FROZEN",
        "gross_cents": 850000,
        "tax_withholding_bps": 2500,
        "benefit_deduction_cents": 17500,
        "version": 1,
        "etag": "v1",
        "revision_note": "compliance_hold",
    },
    {
        "item_id": "PAY-205",
        "employee_name": "Hannah Lindqvist",
        "department": "Operations",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 540000,
        "tax_withholding_bps": 2000,
        "benefit_deduction_cents": 38000,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-206",
        "employee_name": "Mateo Silva",
        "department": "Security",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 750000,
        "tax_withholding_bps": 2400,
        "benefit_deduction_cents": 22500,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-207",
        "employee_name": "Chloe Moreau",
        "department": "Design",
        "sec_code": "PPD",
        "status": "FROZEN",
        "gross_cents": 620000,
        "tax_withholding_bps": 2200,
        "benefit_deduction_cents": 22600,
        "version": 1,
        "etag": "v1",
        "revision_note": "garnishment_review",
    },
    {
        "item_id": "PAY-208",
        "employee_name": "Kenji Takahashi",
        "department": "Infrastructure",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 800000,
        "tax_withholding_bps": 2500,
        "benefit_deduction_cents": 21000,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-209",
        "employee_name": "Amara Okafor",
        "department": "Data Science",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 720000,
        "tax_withholding_bps": 2300,
        "benefit_deduction_cents": 24400,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-210",
        "employee_name": "Lucas Meyer",
        "department": "Treasury",
        "sec_code": "CCD",
        "status": "ACTIVE",
        "gross_cents": 680000,
        "tax_withholding_bps": 2200,
        "benefit_deduction_cents": 18400,
        "version": 1,
        "etag": "v1",
        "revision_note": "post_handover_benefit_update",
    },
    {
        "item_id": "PAY-211",
        "employee_name": "Sofia Rossi",
        "department": "Compliance",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 580000,
        "tax_withholding_bps": 2100,
        "benefit_deduction_cents": 18200,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-212",
        "employee_name": "David Kim",
        "department": "Platform",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 760000,
        "tax_withholding_bps": 2400,
        "benefit_deduction_cents": 27600,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-213",
        "employee_name": "Nadia Al-Mansoor",
        "department": "Risk",
        "sec_code": "PPD",
        "status": "ACTIVE",
        "gross_cents": 660000,
        "tax_withholding_bps": 2200,
        "benefit_deduction_cents": 14800,
        "version": 1,
        "etag": "v1",
        "revision_note": "initial_roster",
    },
    {
        "item_id": "PAY-214",
        "employee_name": "Owen Gallagher",
        "department": "Executive",
        "sec_code": "CCD",
        "status": "FROZEN",
        "gross_cents": 950000,
        "tax_withholding_bps": 2800,
        "benefit_deduction_cents": 34000,
        "version": 1,
        "etag": "v1",
        "revision_note": "board_signoff_pending",
    },
]
