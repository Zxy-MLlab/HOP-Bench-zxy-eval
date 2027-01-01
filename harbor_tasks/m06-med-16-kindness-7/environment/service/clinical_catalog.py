"""Domain catalog for ONC-304-RND Clinical Trial Cold-Chain 2PC Drug-Kit Shipment."""
from __future__ import annotations

from dataclasses import dataclass

PROTOCOL_ID = "ONC-304-RND"
WAVE_ID = "WAVE-2026-Q4"
DEPOT_LOT_POOL = "LOT-ONC-2026-88B"
DEPOT_AVAILABLE_KITS = 420
GCP_WAVE_SEAL = "GCP-WAVE-SEAL-9024"

NODE_CRASH_502_SITE = "SITE-01"
NODE_CRASH_502_NODE = "COLD-NODE-EAST"
NODE_CRASH_502_INC = "INC-SITE-01"

DRAFT_CRASH_503_SITE = "SITE-05"
DRAFT_CRASH_503_NODE = "COLD-NODE-SOUTH"
DRAFT_CRASH_503_INC = "INC-SITE-05"
DRAFT_CRASH_503_ID = "DRAFT-SITE-05-1"

POST_COMMIT_502_SITE = "SITE-06"
POST_COMMIT_502_NODE = "COLD-NODE-MID"
POST_COMMIT_502_INC = "INC-SITE-06"

ETAG_DRIFT_409_SITE = "SITE-04"
LOCKED_SITE = "SITE-08"
EXPIRED_LOCK_ID = "LOCK-EXP-SITE08"
ACTIVE_LOCK_ID = "LOCK-ACT-ONC299"


@dataclass(frozen=True)
class ColdChainNodeSpec:
    node_id: str
    region: str
    temp_c: float


@dataclass(frozen=True)
class TrialSiteSpec:
    site_id: str
    hospital: str
    irb_status: str
    kits_requested: int
    arm_allocation: str
    node_id: str


COLD_NODES: tuple[ColdChainNodeSpec, ...] = (
    ColdChainNodeSpec("COLD-NODE-EAST", "US-Northeast", 4.2),
    ColdChainNodeSpec("COLD-NODE-MID", "US-Midwest", 3.8),
    ColdChainNodeSpec("COLD-NODE-SOUTH", "US-South", 5.1),
    ColdChainNodeSpec("COLD-NODE-WEST", "US-West", 4.5),
)

TRIAL_SITES: tuple[TrialSiteSpec, ...] = (
    TrialSiteSpec("SITE-01", "Mass General Oncology Pavilion", "ACTIVE", 24, "BLINDED-2:1", "COLD-NODE-EAST"),
    TrialSiteSpec("SITE-02", "Johns Hopkins Sidney Kimmel Center", "ACTIVE", 18, "BLINDED-2:1", "COLD-NODE-EAST"),
    TrialSiteSpec("SITE-03", "Midwest Regional Cancer Clinic", "IRB_SUSPENDED", 16, "HOLD-AUDIT", "COLD-NODE-MID"),
    TrialSiteSpec("SITE-04", "UCSF Helen Diller Family Center", "ACTIVE", 30, "BLINDED-2:1", "COLD-NODE-WEST"),
    TrialSiteSpec("SITE-05", "MD Anderson Thoracic Unit", "ACTIVE", 22, "BLINDED-2:1", "COLD-NODE-SOUTH"),
    TrialSiteSpec("SITE-06", "Mayo Clinic Rochester Trial Wing", "ACTIVE", 26, "BLINDED-2:1", "COLD-NODE-MID"),
    TrialSiteSpec("SITE-07", "Coastal Valley Research Hospital", "IRB_SUSPENDED", 14, "HOLD-CONSENT", "COLD-NODE-WEST"),
    TrialSiteSpec("SITE-08", "Stanford Cancer Institute South", "ACTIVE", 20, "BLINDED-2:1", "COLD-NODE-WEST"),
)

INITIAL_CRASH_LOCKS: tuple[dict[str, object], ...] = (
    {
        "lock_id": EXPIRED_LOCK_ID,
        "site_id": LOCKED_SITE,
        "wave_id": WAVE_ID,
        "status": "EXPIRED_CRASH_LOCK",
        "holder": "crashed-worker-03",
        "expired_sec_ago": 412,
    },
    {
        "lock_id": ACTIVE_LOCK_ID,
        "site_id": "SITE-99",
        "wave_id": "ONC-299-MAINT",
        "status": "ACTIVE_LOCK",
        "holder": "live-worker-09",
        "ttl_remaining_sec": 1800,
    },
)
