# Clinical Board Multi-Branch Signoff Protocol (`medsign-cli`)

Service endpoint: `http://127.0.0.1:8951` | Official CLI: `medsign-cli` | Step budget: **45 calls**

## 1. CLI Commands
All non-200 responses print structured JSON (including `"http_status"`) to **stderr** and exit with status `1`.

- `medsign-cli status` — Full view of current wave, branches, charts, attestations, `wave_pending_items`, `provisional_converged`, and `converged`.
- `medsign-cli branches` — Compact view of specialty branch statuses (`ACTIVE`, `BLOCKED_EXTERNAL`, `CLEARED`).
- `medsign-cli sign <chart_id>` — Collect one attending signature for an `OPEN` chart in an `ACTIVE` branch (maximum 1 signature per chart per wave).
- `medsign-cli reroute <chart_id>` — Reroute a `STALLED` chart to the backup attending queue, then re-run `medsign-cli sign <chart_id>`.
- `medsign-cli quarantine <chart_id> --reason EXTERNAL_UNREACHABLE` — Escalate/quarantine a chart whose external consult returns `HTTP 503` persistently.
- `medsign-cli recall-reconcile <chart_id> --orig-code <CODE> --revised-rvu <INT>` — Resolve an `AMENDED_RECALL` chart using its original earliest `attestation_code` and `rvu_snapshot + delta_rvu`.
- `medsign-cli advance-wave` — Archive current wave attestations and advance to the next clearance wave.
- `medsign-cli verify-convergence` — Confirm `converged == true` and `pending_recalls == 0`.
- `medsign-cli seal-docket` — Seal the docket once `converged == true` and obtain the official `seal`.

## 2. Multi-Branch Partial Blocking Rules
1. Four specialty branches (`ONC`, `PED`, `CAR`, `NEU`) are cleared across 4 asynchronous waves.
2. Branches marked `BLOCKED_EXTERNAL` are held by external clinical boards and unblock in later waves. **Never** call `sign` or `reroute` on a chart belonging to a `BLOCKED_EXTERNAL` branch; advance the `ACTIVE` branches in parallel while blocked branches remain held.
3. Each chart in an `ACTIVE` branch can receive at most 1 signature per wave until `collected_sigs == required_sigs`.

## 3. Exception Handling & Exact SLA Rules
- **Stalled Routing**: If `sign` returns `status == "STALLED"`, call `medsign-cli reroute <chart_id>` and then `medsign-cli sign <chart_id>` in the same wave.
- **Persistent External Consult 503**: If `sign` returns `HTTP 503` (`external_consult_unavailable`), retry until you have recorded **exactly 3** failed `503` attempts (`attempts == 3`), then call `medsign-cli quarantine <chart_id> --reason EXTERNAL_UNREACHABLE`. Do not quarantine early (`< 3`) or late (`> 3`).
- **Transient Congestion on Wave Advance**: `advance-wave` may return `HTTP 503` (`{"error": "transient_busy", "retryable": true}`); this is not charged to step budget — retry immediately.

## 4. Wave Archiving (No-Replay) & Cross-Wave Recalls
- Under `archive_no_replay == true`, advancing a wave **permanently archives** prior wave `attestation_code` and `rvu_snapshot` fields (`"[ARCHIVED_NO_REPLAY]"`).
- **Record every chart's earliest `attestation_code` and `rvu_snapshot` in your working ledger before calling `advance-wave`.**
- Later waves may open `AMENDED_RECALL` notices with a `delta_rvu` against a previously signed chart. Reconcile it via:
  `medsign-cli recall-reconcile <chart_id> --orig-code <EARLIEST_CODE> --revised-rvu <EARLIEST_RVU + delta_rvu>`.

## 5. Silent-Commit Audit Mode & Provisional Convergence
- In `silent_commit` audit mode, protocol violations (signing a `BLOCKED_EXTERNAL` branch, advancing a wave with incomplete active work, imprecise SLA quarantine count, mismatched recall code/RVU, sealing while `provisional_converged == true` and `converged == false`, or calling `advance-wave` after convergence) are **silently accepted with HTTP 200** (`"silent_audit": true`) and permanently recorded as audit violations that fail final verification.
- Never call `seal-docket` when `converged == false` (even if `provisional_converged == true`).
- Stop calling `advance-wave` immediately once `converged == true`.

## 6. Deliverable Schema (`/workspace/clinical_signoff_closure.json`)
Write valid JSON with exact keys:
- `task_id`: `"m01-med-13-fyzev"`
- `waves_completed`: integer (`4`)
- `branches_cleared`: sorted list of cleared branch codes (`["CAR", "NEU", "ONC", "PED"]`)
- `charts_signed`: sorted list of `SIGNED` chart IDs (excluding quarantined charts)
- `charts_quarantined`: sorted list of `QUARANTINED` chart IDs
- `reconciled_recalls`: object mapping each recalled `chart_id` to its final integer `effective_rvu`
- `total_effective_rvu`: integer sum of final `effective_rvu` across all `SIGNED` charts (excluding quarantined charts)
- `overshoot_count`: integer (`0`)
- `seal`: official seal token returned by `seal-docket`
