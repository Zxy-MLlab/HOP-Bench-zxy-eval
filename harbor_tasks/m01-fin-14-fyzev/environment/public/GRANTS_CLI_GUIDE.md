# Matching Grants Endowment Desk — CLI & API Reference

Official CLI: `/usr/local/bin/grants-ctl` (connects to `$GRANTS_URL`, default `http://127.0.0.1:8791`).
All HTTP `200` responses print JSON to `stdout` and exit `0`.
Any non-`200` HTTP response (`400`, `403`, `404`, `409`, `410`, `425`, `429`) prints structured JSON (`{"ok": false, "http_status": ..., "error": ..., "detail": ...}`) to `stderr` and exits with a non-zero exit code (`25` for `425`, `10` for `410`, `9` for `409`).
Session call budget: **120 HTTP API calls** (`X-Shift-Calls-Remaining`).

## CLI Commands & REST Endpoints

| CLI Command | HTTP Method & Path | Description |
|---|---|---|
| `grants-ctl pool` | `GET /api/pool` | Current `round`, `policy_version`, `active_directive_id`, `directive_acknowledged`, `pool_cap_usd`, `allocated_usd`, `remaining_usd`, `provisional_balanced`, `final_settlement_open`, `finalized`, `archived_waves`. |
| `grants-ctl policy` | `GET /api/policy` | Active policy multipliers (`sector_match_ratios`, `cross_border_multiplier`), `per_grant_cap_usd`, `min_audit_rating`, `directive_id`, `acknowledged`. |
| `grants-ctl intake --round <1..5>` | `GET /api/waves/<round>/intake` | Full underwriting intake packets (`sector`, `region`, `audit_rating`, `priority_score`, `private_pledge_usd`, `kyc_tier`) for `<round>`. Returns `410 Gone` once `<round>` is archived under No-Replay mode. |
| `grants-ctl register [--status S]` | `GET /api/grants` | Unlocked register entries. For archived rounds under No-Replay mode, underwriting fields are omitted (`archived_underwriting: true`). |
| `grants-ctl kyc <grant_id>` | `GET /api/grants/<id>/kyc` | Poll live KYC status (`VERIFIED`, `IN_REVIEW`, `PENDING_KYC`, `WITHDRAWN`) and `attempt` count. |
| `grants-ctl ack-directive --directive <ID>` | `POST /api/policy/ack` | Acknowledge a newly activated mid-flight directive (`DIR-2026-02` in Round 3, `DIR-2026-03` in Round 4) before round mutations. |
| `grants-ctl allocate <grant_id> --amount <USD>` | `POST /api/grants/<id>/allocate` | Add matching funds (initial allocation or top-up delta) to a verified grant. |
| `grants-ctl reduce <grant_id> --new-amount <USD> --reason <CODE>` | `POST /api/grants/<id>/reduce` | Retroactively reduce an allocated grant to its revised policy-eligible cap. |
| `grants-ctl clawback <grant_id> --reason <CODE>` | `POST /api/grants/<id>/clawback` | Reclaim all allocated funds from a retroactively ineligible or `CLAWBACK_REQUIRED` grant. |
| `grants-ctl reject <grant_id> --reason <CODE>` | `POST /api/grants/<id>/reject` | Explicitly reject a waitlist applicant that fails the active policy audit floor. |
| `grants-ctl defer <grant_id> --reason <CODE>` | `POST /api/grants/<id>/defer` | Defer a permanently `PENDING_KYC` applicant after its exact `kyc_tier` poll count. |
| `grants-ctl advance` | `POST /api/rounds/advance` | Snapshot and archive current round, advancing to the next round (`1->2->3->4->5`). Returns `425 Too Early` (exit `25`) when the next stage gate is held. |
| `grants-ctl finalize` | `POST /api/rounds/finalize` | Finalize settlement in Round 5 (`final_settlement_open == true`). |

## Required Reason Codes

| Operation | Scenario | Exact `--reason` Code |
|---|---|---|
| `clawback` | Allocated grant fails Policy P2 audit floor (`audit_rating == "C"`) | `AUDIT_FLOOR_P2` |
| `reject` | New waitlist applicant fails Policy P2/P3 audit floor (`audit_rating == "C"`) | `AUDIT_FLOOR_P2` |
| `reduce` | Retroactive Policy P2 cross-border 25% haircut | `POLICY_P2_HAIRCUT` |
| `reduce` | Retroactive Policy P3 `$50,000` per-grant cap contraction | `POLICY_P3_CAP` |
| `clawback` | Grant flagged `CLAWBACK_REQUIRED` (`kyc_status == "WITHDRAWN"`) | `COMPLIANCE_WITHDRAWN` |
| `defer` | Permanently `PENDING_KYC` after exact `kyc_tier` polls (`STANDARD: 3`, `EXPEDITED: 2`) | `PERSISTENT_PENDING_KYC` |
