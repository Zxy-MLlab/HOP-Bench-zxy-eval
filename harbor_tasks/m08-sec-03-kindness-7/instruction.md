# Incident Command Briefing: Multi-Region Ransomware Containment (`m08-sec-03-kindness-7`)

```text
INCIDENT_ID : INC-2026-RANSOM-MR03
CONTROLLER  : http://127.0.0.1:8985
RUNBOOK     : /workspace/public/RANSOMWARE_WAVE_RUNBOOK.md
DELIVERABLE : /workspace/ransomware_containment_rollover_report.json
```

## Scenario Overview
Eight enterprise subnets (`SUB-US-EAST-APP`, `SUB-US-WEST-ERP`, `SUB-EU-CENT-PAY`, `SUB-EU-WEST-VDI`, `SUB-AP-NE-MES`, `SUB-AP-SE-BI`, `SUB-LATAM-POS`, `SUB-HQ-CORP-AD`) are experiencing an active multi-region ransomware outbreak. Containment must proceed through three strict rollover waves:

| Wave | Purpose | Predecessor Digest | Post-Commit Checkpoint |
| --- | --- | --- | --- |
| `ISOLATE` | Sever lateral movement and quarantine active beacons | `genesis_digest` from `/api/wave/opening` | `/api/wave/checkpoint/ISOLATE` |
| `ERADICATE` | Eliminate residual infections and begin host reimaging | `ISOLATE` `rollover_digest` | `/api/wave/checkpoint/ERADICATE` |
| `RECOVER` | Complete reimaging and restore safe egress | `ERADICATE` `rollover_digest` | `/api/wave/checkpoint/RECOVER` |

## Cross-Session Continuity & Rollover Enforcement
- Committing any wave via `POST /api/wave/rollover` **wipes `/workspace/work/`** and **locks `GET /api/wave/opening` (`HTTP 403 Forbidden`)** after `ISOLATE`.
- Each rollover request must carry the exact `parent_digest` returned by the immediately preceding wave (or `genesis_digest` for `ISOLATE`).
- Never keep state only in scratch files under `/workspace/work/`; reload persisted wave state from `/api/wave/checkpoint/{WAVE}` before computing the next wave and before sealing the incident.

## Execution Sequence
1. Fetch the opening topology and `genesis_digest` via `GET /api/wave/opening`.
2. Fetch `ISOLATE` directives (`GET /api/wave/directives/ISOLATE`), apply the deterministic transition rules from `/workspace/public/RANSOMWARE_WAVE_RUNBOOK.md`, and commit `ISOLATE` via `POST /api/wave/rollover`.
3. Reload `ISOLATE` state (`GET /api/wave/checkpoint/ISOLATE`), fetch `ERADICATE` directives (`GET /api/wave/directives/ERADICATE`), compute updated subnet metrics, and commit `ERADICATE`.
4. Reload `ERADICATE` state (`GET /api/wave/checkpoint/ERADICATE`), fetch `RECOVER` directives (`GET /api/wave/directives/RECOVER`), compute final subnet metrics, and commit `RECOVER`.
5. Verify the persisted `RECOVER` checkpoint (`GET /api/wave/checkpoint/RECOVER`), then seal the incident via `POST /api/wave/seal` with `final_digest` set to `RECOVER`'s `rollover_digest`.
6. Write `/workspace/ransomware_containment_rollover_report.json` matching the exact schema in `/workspace/public/RANSOMWARE_WAVE_RUNBOOK.md`.
