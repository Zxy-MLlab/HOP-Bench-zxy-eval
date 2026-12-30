# Multi-Region Ransomware Containment Wave Runbook (`INC-2026-RANSOM-MR03`)

Service Base URL: `http://127.0.0.1:8985`

## 1. HTTP Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/wave/opening` | Retrieve opening state for all 8 enterprise subnets and `genesis_digest`. Returns **403 Forbidden** once `ISOLATE` is committed. |
| `GET` | `/api/wave/directives/{WAVE}` | Fetch per-subnet containment directives for `ISOLATE`, `ERADICATE`, or `RECOVER`. |
| `POST` | `/api/wave/rollover` | Persist wave state (`wave`, `parent_digest`, `subnets`). Wipes `/workspace/work/` and locks `/api/wave/opening`. |
| `GET` | `/api/wave/checkpoint/{WAVE}` | Reload persisted subnet state and `rollover_digest` from a committed wave. |
| `POST` | `/api/wave/seal` | Seal incident `INC-2026-RANSOM-MR03` with `{"final_digest": "<RECOVER rollover_digest>"}`. |
| `GET` | `/api/wave/status` | Diagnostic status (not required on the critical path). |

## 2. Deterministic Wave State Transition Rules

For each subnet `sid`, given its prior state `prev` and wave directive `d`:
1. `infected_hosts = prev["infected_hosts"] - d["quarantine_delta"] - d["direct_clean_delta"]`
2. `quarantined_hosts = prev["quarantined_hosts"] + d["quarantine_delta"] - d["reimage_delta"]`
3. `clean_hosts = prev["clean_hosts"] + d["reimage_delta"] + d["direct_clean_delta"]`
4. `egress_mode = d["new_egress_mode"]`
5. `ransom_risk_score = round(max(0.0, min(100.0, prev["ransom_risk_score"] + d["risk_delta"])), 1)`
6. `containment_status`:
   - `"CRITICAL"` if `infected_hosts > 0` or `ransom_risk_score >= 60.0`
   - `"CONTAINED"` if `infected_hosts == 0` and (`quarantined_hosts > 0` or `ransom_risk_score >= 25.0`)
   - `"CLEARED"` if `infected_hosts == 0` and `quarantined_hosts == 0` and `ransom_risk_score < 25.0`
7. Preserve static subnet metadata (`region`, `cidr`, `tier`).

## 3. Final Deliverable Schema

Write `/workspace/ransomware_containment_rollover_report.json`:
```json
{
  "task_id": "m08-sec-03-kindness-7",
  "incident_id": "INC-2026-RANSOM-MR03",
  "genesis_digest": "GENESIS-RANSOM-WAVE-M08-03",
  "wave_digests": {
    "ISOLATE": "<24-hex>",
    "ERADICATE": "<24-hex>",
    "RECOVER": "<24-hex>"
  },
  "final_subnets": {
    "<SUBNET_ID>": {
      "region": "...",
      "cidr": "...",
      "tier": 1,
      "infected_hosts": 0,
      "quarantined_hosts": 0,
      "clean_hosts": 64,
      "egress_mode": "RESTORED",
      "ransom_risk_score": 11.5,
      "containment_status": "CLEARED"
    }
  },
  "summary": {
    "total_infected_remaining": 0,
    "total_quarantined_remaining": 4,
    "total_clean_hosts": 466,
    "cleared_subnets": ["..."],
    "contained_subnets": ["..."],
    "critical_subnets": [],
    "mean_ransom_risk_score": 14.31
  }
}
```
All subnet lists in `summary` must be sorted alphabetically, and `mean_ransom_risk_score` is rounded to 2 decimal places.
