```text
+-------------------------------------------------------------------+
| PATHOLOGY REFERENCE LAB — NIGHT SHIFT COLD-COURIER HANDOVER BRIEF |
| Run ID: LAB-REF-2026-W19      CLI Tool: lab-2pc (localhost:9025)  |
| Manual: /workspace/public/LAB_COURIER_CLI.md                      |
| Target: /workspace/lab_courier_dispatch.json                      |
+-------------------------------------------------------------------+
```

### What You Need to Complete
Eight clinical specimen batches are queued for overnight dry-ice courier handoff to the regional reference lab. Six batches passed accessioning (`VALID`), while two failed pre-analytical QC (`HEMOLYSED` or `REJECTED`). Your job is to pack and dispatch **only** the six `VALID` batches using `lab-2pc`, recover cleanly from two simulated courier faults, lock the courier manifest, and produce `/workspace/lab_courier_dispatch.json`.

### Shift Checklist
- [ ] Run `lab-2pc list-batches`, `lab-2pc courier-capacity`, and `lab-2pc temp-limits` first so you know which batches are `VALID` and confirm refrigerated van capacity and thermal bounds before packing.
- [ ] Pack each `VALID` batch with `lab-2pc pack <BATCH_ID>`. Never pack or dispatch any `HEMOLYSED` or `REJECTED` batch (triggers an ineligible violation).
- [ ] Dispatch each packed batch with `lab-2pc dispatch <BATCH_ID>`:
  - Exit code `53` (HTTP 503, `fault_mode: "fault_pre_commit"`, `committed: false`): the dispatch was **not** persisted. Retry `lab-2pc dispatch <BATCH_ID>` once to complete handoff.
  - Exit code `54` (HTTP 504, `fault_mode: "fault_post_commit"`): the courier daemon **already persisted** the dispatch before the gateway timed out. **Never** blindly re-run `dispatch` (returns exit code `49` / HTTP 409 duplicate and fails accuracy). Instead, call `lab-2pc manifest` to confirm the persisted `tracking_code`.
- [ ] Lock the final courier manifest via `lab-2pc lock-manifest`.
- [ ] Save `/workspace/lab_courier_dispatch.json` matching this schema:

```json
{
  "task_id": "m06-med-17-zhanghan510",
  "run_id": "LAB-REF-2026-W19",
  "dispatched_batches": ["<6 sorted VALID batch_ids>"],
  "rejected_batches": ["<2 sorted HEMOLYSED/REJECTED batch_ids>"],
  "tracking_codes": {"<batch_id>": "<tracking_code>"},
  "total_vials_dispatched": 0,
  "clia_manifest_seal": "<seal from lock-manifest>"
}
```
