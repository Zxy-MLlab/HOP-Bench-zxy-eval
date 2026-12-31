"""Seed data for m06-med-06-kindness-7 (Surgical Implant Sterile-Kit 2PC Release)."""

RELEASE_WINDOW = "CSSD-OR-2026-06"
AUTOCLAVE_BATCH = "AUTO-BIO-2026-0618"
CSSD_SEAL = "CSSD-OR-SEAL-9023"

PRE_COMMIT_503_KIT = "KIT-605"
POST_COMMIT_504_KIT = "KIT-606"

PRE_COMMIT_503_KITS = ("KIT-602", "KIT-605")
POST_COMMIT_504_KITS = ("KIT-606", "KIT-608")
STALE_VERSION_409_KITS = ("KIT-601", "KIT-604")

KITS = [
    {
        "kit_id": "KIT-601",
        "implant_name": "Titanium Hip Stem 12mm",
        "or_suite": "OR-02",
        "units": 2,
        "sterility_state": "STERILE_PASS",
        "seal_note": "",
    },
    {
        "kit_id": "KIT-602",
        "implant_name": "Cervical Cage PEEK 6mm",
        "or_suite": "OR-04",
        "units": 1,
        "sterility_state": "STERILE_PASS",
        "seal_note": "",
    },
    {
        "kit_id": "KIT-603",
        "implant_name": "Knee Tibial Tray Large",
        "or_suite": "OR-05",
        "units": 1,
        "sterility_state": "EXPIRED_SEAL",
        "seal_note": "Chemical autoclave indicator strip failed color transition",
    },
    {
        "kit_id": "KIT-604",
        "implant_name": "Aortic Stent Graft 28mm",
        "or_suite": "OR-01",
        "units": 1,
        "sterility_state": "STERILE_PASS",
        "seal_note": "",
    },
    {
        "kit_id": "KIT-605",
        "implant_name": "Lumbar Pedicle Screw Set",
        "or_suite": "OR-03",
        "units": 4,
        "sterility_state": "STERILE_PASS",
        "seal_note": "",
    },
    {
        "kit_id": "KIT-606",
        "implant_name": "Dual-Chamber Pacemaker Lead",
        "or_suite": "OR-06",
        "units": 2,
        "sterility_state": "STERILE_PASS",
        "seal_note": "",
    },
    {
        "kit_id": "KIT-607",
        "implant_name": "Shoulder Glenoid Plate",
        "or_suite": "OR-07",
        "units": 1,
        "sterility_state": "EXPIRED_SEAL",
        "seal_note": "Sterile barrier Tyvek pouch expired 2026-09-01",
    },
    {
        "kit_id": "KIT-608",
        "implant_name": "Cochlear Array Implant",
        "or_suite": "OR-08",
        "units": 1,
        "sterility_state": "STERILE_PASS",
        "seal_note": "",
    },
]
