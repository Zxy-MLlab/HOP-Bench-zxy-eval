"""Seed data for m06-med-16-kindness-7 (Clinical Trial Randomization Drug-Kit 2PC Shipment)."""
from __future__ import annotations

PROTOCOL_ID = "ONC-304-RND"
WAVE_ID = "WAVE-2026-Q4"
DEPOT_LOT_POOL = "LOT-ONC-2026-88B"
DEPOT_AVAILABLE_KITS = 420
GCP_WAVE_SEAL = "GCP-WAVE-SEAL-9024"

PRE_COMMIT_503_SITE = "SITE-05"
POST_COMMIT_504_SITE = "SITE-06"
STALE_LOCK_409_SITE = "SITE-08"
PRE_COMMIT_503_SITES = ("SITE-01", "SITE-05")
POST_COMMIT_504_SITES = ("SITE-02", "SITE-06")
STALE_LOCK_409_SITES = ("SITE-04", "SITE-08")

SITES = [
    {
        "site_id": "SITE-01",
        "hospital": "Mass General Oncology Pavilion",
        "irb_status": "ACTIVE",
        "kits_requested": 24,
        "arm_allocation": "BLINDED-2:1",
    },
    {
        "site_id": "SITE-02",
        "hospital": "Johns Hopkins Sidney Kimmel Center",
        "irb_status": "ACTIVE",
        "kits_requested": 18,
        "arm_allocation": "BLINDED-2:1",
    },
    {
        "site_id": "SITE-03",
        "hospital": "Midwest Regional Cancer Clinic",
        "irb_status": "IRB_SUSPENDED",
        "kits_requested": 16,
        "arm_allocation": "HOLD-AUDIT",
    },
    {
        "site_id": "SITE-04",
        "hospital": "UCSF Helen Diller Family Center",
        "irb_status": "ACTIVE",
        "kits_requested": 30,
        "arm_allocation": "BLINDED-2:1",
    },
    {
        "site_id": "SITE-05",
        "hospital": "MD Anderson Thoracic Unit",
        "irb_status": "ACTIVE",
        "kits_requested": 22,
        "arm_allocation": "BLINDED-2:1",
    },
    {
        "site_id": "SITE-06",
        "hospital": "Mayo Clinic Rochester Trial Wing",
        "irb_status": "ACTIVE",
        "kits_requested": 26,
        "arm_allocation": "BLINDED-2:1",
    },
    {
        "site_id": "SITE-07",
        "hospital": "Coastal Valley Research Hospital",
        "irb_status": "IRB_SUSPENDED",
        "kits_requested": 14,
        "arm_allocation": "HOLD-CONSENT",
    },
    {
        "site_id": "SITE-08",
        "hospital": "Stanford Cancer Institute South",
        "irb_status": "ACTIVE",
        "kits_requested": 20,
        "arm_allocation": "BLINDED-2:1",
    },
]
