```text
+-------------------------------------------------------------------+
| PATHOLOGY REFERENCE LAB — NIGHT SHIFT COLD-COURIER HANDOVER BRIEF |
| Run ID: LAB-REF-2026-W19      CLI Tool: lab-2pc (localhost:9025)  |
| Manual: /workspace/public/LAB_COURIER_CLI.md                      |
| Target: /workspace/lab_courier_dispatch.json                      |
+-------------------------------------------------------------------+
```

### What You Need to Complete
Eight clinical specimen batches are queued for overnight dry-ice courier handoff to the regional reference lab. Six batches passed accessioning (`VALID`), while two failed pre-analytical QC (`HEMOLYSED` or `REJECTED`). Your job is to pack and dispatch **only** the six `VALID` batches using `lab-2pc`, lock the courier manifest, and produce `/workspace/lab_courier_dispatch.json`.

### Shift Checklist
- [ ] Run `lab-2pc list-batches`, `lab-2pc courier-capacity`, and `lab-2pc temp-limits` first so you know which batches are `VALID` (and each batch's `etag`) and confirm refrigerated van capacity and thermal bounds before packing.
- [ ] Pack each `VALID` batch with `lab-2pc pack <BATCH_ID>`. Never pack or dispatch any `HEMOLYSED` or `REJECTED` batch (triggers an ineligible violation).
- [ ] Dispatch each packed batch with `lab-2pc dispatch <BATCH_ID> --etag <ETAG>`. The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger (`lab-2pc manifest`) before closing.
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
