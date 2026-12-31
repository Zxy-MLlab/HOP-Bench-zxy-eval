"""Seed data for m06-med-03-felix-robot (Radiology Contrast-Agent Inventory Allocation 2PC)."""

QUEUE_ID = "RAD-CONTRAST-2026-AM"
VAULT_ID = "RIS-VAULT-WEST-02"
RIS_SEAL = "RIS-CONTRAST-SEAL-9022"

PRE_COMMIT_503_ORDER = "IMG-305"
POST_COMMIT_504_ORDER = "IMG-306"
STALE_VERSION_409_ORDER = "IMG-304"

ORDERS = [
    {
        "order_id": "IMG-301",
        "modality": "CT-Angio Chest",
        "agent": "Iohexol-350",
        "volume_ml": 100,
        "egfr": 78,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-302",
        "modality": "MRI-Brain",
        "agent": "Gadobutrol-1.0",
        "volume_ml": 10,
        "egfr": 85,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-303",
        "modality": "CT-Thorax",
        "agent": "Iohexol-350",
        "volume_ml": 120,
        "egfr": 22,
        "clearance_status": "RENAL_BLOCKED",
        "block_reason": "eGFR 22 mL/min below 30 mL/min iodinated contrast threshold",
    },
    {
        "order_id": "IMG-304",
        "modality": "CT-Abdomen",
        "agent": "Iopamidol-370",
        "volume_ml": 110,
        "egfr": 64,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-305",
        "modality": "CT-Head Perfusion",
        "agent": "Iohexol-350",
        "volume_ml": 90,
        "egfr": 71,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-306",
        "modality": "MRI-Liver",
        "agent": "Gadoxetate-0.25",
        "volume_ml": 15,
        "egfr": 69,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
    {
        "order_id": "IMG-307",
        "modality": "MRI-Pelvis",
        "agent": "Gadobutrol-1.0",
        "volume_ml": 12,
        "egfr": 19,
        "clearance_status": "RENAL_BLOCKED",
        "block_reason": "eGFR 19 mL/min Stage 4 CKD gadolinium contraindication",
    },
    {
        "order_id": "IMG-308",
        "modality": "CT-Pelvis",
        "agent": "Iopamidol-370",
        "volume_ml": 95,
        "egfr": 82,
        "clearance_status": "CLEARED",
        "block_reason": "",
    },
]
