# Forensic Chain-of-Custody CLI Manual (`forensic-coc`)

Case ID: `DFIR-2026-8841`
Seized Evidence Set: 8 disk images (`IMG-DF01` through `IMG-DF08`) transferred across 3 custodians in order:
`TRIAGE` -> `IMAGING` -> `LAB_ANALYSIS`

## CLI Subcommands

- `forensic-coc opening`
  Returns `genesis_digest` and the opening 8-image manifest. Permanently locked (`HTTP 403`) after `TRIAGE` handoff.
- `forensic-coc events --custodian <TRIAGE|IMAGING|LAB_ANALYSIS>`
  Returns the ordered custody events for the active custodian.
- `forensic-coc handoff --custodian <CUSTODIAN> --parent-digest <DIGEST> --images-json '<JSON>'` (or `--images-file <PATH>`)
  Persists the custodian checkpoint in SQLite, computes a 24-hex SHA-256 `handoff_digest`, wipes `/workspace/work/`, and locks `opening`.
- `forensic-coc checkpoint --custodian <CUSTODIAN>`
  Reloads the persisted `images`, `parent_digest`, and `handoff_digest` for a committed custodian.
- `forensic-coc verify-chain --final-digest <LAB_ANALYSIS_DIGEST>`
  Verifies the complete 3-custodian SHA-256 `parent_digest` chain and returns `chain_fingerprint`.
- `forensic-coc finalize --final-digest <LAB_ANALYSIS_DIGEST>`
  Seals the closed dossier (requires `verify-chain` first) and returns `custody_seal`.

## Custody Event Transition Rules

Process a custodian's events in ascending `seq` order starting from the prior custodian's persisted `images` map (or `opening` for `TRIAGE`):

1. `CATALOG_ARTIFACTS`:
   - `artifact_count = artifact_count + artifact_delta`
   - `integrity_score = max(0, min(100, integrity_score + integrity_delta))`
2. `VERIFY_SECTOR_HASH`:
   - `integrity_score = max(0, min(100, integrity_score + integrity_delta))`
   - If `clears_seal_break` is `true`, set `seal_broken = false`.
3. `SEAL_BREAK_ALERT`:
   - `integrity_score = max(0, integrity_score - integrity_penalty)`
   - Set `seal_broken = true`.
4. `CORRUPT_SECTOR_EXCLUDE`:
   - Set `excluded = true`.
5. `NOISE_PING` and `DUPLICATE_LOG`:
   - Ignore completely.

After processing all events for `<CUSTODIAN>`, recompute `custody_status` and `tamper_alert` for every disk image:
- If `excluded` is `true`:
  - `custody_status = "EXCLUDED_CORRUPT"`, `tamper_alert = true`
- Else if `seal_broken` is `true` OR `integrity_score < min_integrity`:
  - `custody_status = "QUARANTINED_TAMPER"`, `tamper_alert = true`
- Else if `<CUSTODIAN> == "TRIAGE"`:
  - `custody_status = "SEIZED"`, `tamper_alert = false`
- Else if `<CUSTODIAN> == "IMAGING"`:
  - `custody_status = "ACQUIRED"`, `tamper_alert = false`
- Else (`LAB_ANALYSIS`):
  - `custody_status = "ANALYZED"`, `tamper_alert = false`

## Final Deliverable (`/workspace/forensic_custody_dossier.json`)

```json
{
  "task_id": "m08-sec-09-dhtaaa123",
  "case_id": "DFIR-2026-8841",
  "custodian_digests": {
    "TRIAGE": "<24-hex>",
    "IMAGING": "<24-hex>",
    "LAB_ANALYSIS": "<24-hex>"
  },
  "chain_fingerprint": "<20-hex from verify-chain>",
  "final_images": { "<image_id>": { ... } },
  "admissible_images": ["..."],
  "quarantined_images": ["..."],
  "excluded_images": ["..."],
  "total_artifacts_extracted": 0,
  "custody_seal": "<seal from finalize>"
}
```
All image ID lists (`admissible_images`, `quarantined_images`, `excluded_images`) must be sorted alphabetically.
`admissible_images` contains images whose final `custody_status == "ANALYZED"`.
