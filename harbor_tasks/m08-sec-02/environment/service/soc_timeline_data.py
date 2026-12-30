"""SOC 3-phase IR timeline seed data (m08-sec-02)."""

BASELINE_RISK = {
    "edge-gw-01": 45, "auth-idp-02": 70, "k8s-ctrl-03": 55, "db-prim-04": 80,
    "ci-build-05": 35, "mail-rel-06": 25, "jump-adm-07": 65, "siem-idx-08": 40,
}

PHASE_FINDINGS = {
    "TRIAGE": [
        {"host": "edge-gw-01",  "delta": 25,  "verdict": "CONFIRMED_IOC"},
        {"host": "jump-adm-07", "delta": 20,  "verdict": "CONFIRMED_IOC"},
        {"host": "mail-rel-06", "delta": -10, "verdict": "BENIGN_CLEAR"},
        {"host": "db-prim-04",  "delta": 15,  "verdict": "UNVERIFIED_TIP"},
    ],
    "CONTAINMENT": [
        {"host": "auth-idp-02", "delta": -30, "verdict": "PATCHED_REDUCE"},
        {"host": "k8s-ctrl-03", "delta": 30,  "verdict": "CONFIRMED_IOC"},
        {"host": "ci-build-05", "delta": 15,  "verdict": "CONFIRMED_IOC"},
        {"host": "siem-idx-08", "delta": -20, "verdict": "UNVERIFIED_TIP"},
    ],
    "ERADICATION": [
        {"host": "db-prim-04",  "delta": -35, "verdict": "PATCHED_REDUCE"},
        {"host": "edge-gw-01",  "delta": -20, "verdict": "PATCHED_REDUCE"},
        {"host": "siem-idx-08", "delta": 10,  "verdict": "CONFIRMED_IOC"},
    ],
}

SEAL_TOKEN = "SOC-IR-M08-02"
