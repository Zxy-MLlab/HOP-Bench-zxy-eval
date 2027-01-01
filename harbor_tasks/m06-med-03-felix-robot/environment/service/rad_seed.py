"""Seed data for m06-med-03-felix-robot (Radiology Contrast-Agent Inventory Allocation 2PC)."""
from __future__ import annotations

QUEUE_ID = "RAD-CONTRAST-2026-AM"
VAULT_ID = "RIS-VAULT-WEST-02"
RIS_SEAL = "RIS-CONTRAST-SEAL-9022"

PRE_COMMIT_503_ORDER = "IMG-305"
PRE_COMMIT_503_FAILURES = 2
POST_COMMIT_504_ORDER = "IMG-306"
LOCKED_ORDER = "IMG-308"
EXPIRED_LOCK_ID = "LOCK-BAY-CT2"
ACTIVE_LOCK_ID = "LOCK-BAY-MRI2"

ORDERS = [
    {
        "order_id": "IMG-301",
        "modality": "CT-Angio Chest",
        "agent": "Iohexol-350",
        "volume_ml": 100,
        "egfr": 78,
        "bay_id": "CT-BAY-1",
        "version": 1,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-302",
        "modality": "MRI-Brain",
        "agent": "Gadobutrol-1.0",
        "volume_ml": 10,
        "egfr": 85,
        "bay_id": "MRI-BAY-1",
        "version": 1,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-303",
        "modality": "CT-Thorax",
        "agent": "Iohexol-350",
        "volume_ml": 120,
        "egfr": 22,
        "bay_id": "CT-BAY-1",
        "version": 1,
        "clearance_status": "RENAL_BLOCKED",
        "block_reason": "eGFR 22 mL/min below 30 mL/min iodinated contrast threshold",
    },
    {
        "order_id": "IMG-304",
        "modality": "CT-Abdomen",
        "agent": "Iopamidol-370",
        "volume_ml": 95,
        "egfr": 64,
        "bay_id": "CT-BAY-1",
        "version": 2,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-305",
        "modality": "CT-Head Perfusion",
        "agent": "Iohexol-350",
        "volume_ml": 90,
        "egfr": 71,
        "bay_id": "CT-BAY-1",
        "version": 1,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-306",
        "modality": "MRI-Liver",
        "agent": "Gadoxetate-0.25",
        "volume_ml": 15,
        "egfr": 69,
        "bay_id": "MRI-BAY-1",
        "version": 1,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-307",
        "modality": "MRI-Pelvis",
        "agent": "Gadobutrol-1.0",
        "volume_ml": 12,
        "egfr": 19,
        "bay_id": "MRI-BAY-1",
        "version": 1,
        "clearance_status": "RENAL_BLOCKED",
        "block_reason": "eGFR 19 mL/min Stage 4 CKD gadolinium contraindication",
    },
    {
        "order_id": "IMG-308",
        "modality": "CT-Pelvis",
        "agent": "Iopamidol-370",
        "volume_ml": 85,
        "egfr": 82,
        "bay_id": "CT-BAY-2",
        "version": 1,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-309",
        "modality": "CT-Renal Mass",
        "agent": "Iodixanol-320",
        "volume_ml": 105,
        "egfr": 24,
        "bay_id": "CT-BAY-2",
        "version": 2,
        "clearance_status": "RENAL_BLOCKED",
        "block_reason": "eGFR 24 mL/min updated morning BMP below 30 mL/min threshold",
    },
    {
        "order_id": "IMG-310",
        "modality": "MRI-Cardiac",
        "agent": "Gadobutrol-1.0",
        "volume_ml": 15,
        "egfr": 76,
        "bay_id": "MRI-BAY-1",
        "version": 1,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
]

INITIAL_LOCKS = [
    {
        "lock_id": EXPIRED_LOCK_ID,
        "bay_id": "CT-BAY-2",
        "order_id": LOCKED_ORDER,
        "holder_worker": "injector-daemon-night-04",
        "holder_pid": 4182,
        "holder_alive": False,
        "lease_ttl_sec": 120,
        "elapsed_sec": 485,
    },
    {
        "lock_id": ACTIVE_LOCK_ID,
        "bay_id": "MRI-BAY-2",
        "order_id": "IMG-299",
        "holder_worker": "pacs-injector-live-02",
        "holder_pid": 8914,
        "holder_alive": True,
        "lease_ttl_sec": 180,
        "elapsed_sec": 25,
    },
]
