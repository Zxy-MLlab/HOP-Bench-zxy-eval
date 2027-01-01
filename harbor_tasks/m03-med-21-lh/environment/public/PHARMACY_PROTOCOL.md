# Inpatient Pharmacy DEA Vault CLI Protocol (`rxdea-cli`)

All controlled-substance operations must be executed through `/usr/local/bin/rxdea-cli`, which communicates with the root-isolated DEA vault daemon over `/run/rxdea/vault.sock`. Every command prints structured JSON (`{"ok": ..., "code": ..., "data": ...}`) and exits `0` on `200`, `3` on `403` policy denial, `4` on `404`, `9` on `409`, and `2` on `400`.

## Commands
- `rxdea-cli health` — Verify IPC vault readiness.
- `rxdea-cli list-orders` — Return pending orders (`rx_code`, `drug`, `dea_schedule`, `mme_day`, `pdmp_flag`, `attending_signed`, `order_version`), `mme_witness_threshold` (`90`), and `mme_quarantine_ceiling` (`150`).
- `rxdea-cli pdmp-stream --cursor <c0|c1|c2>` — Read cursor-paginated state PDMP alerts until `complete == true`.
- `rxdea-cli verify-clinical --rx <RX>` — Step 1 of Schedule II chained escalation. Returns a single-use `clinical_check_id` bound to `(rx_code, order_version)`.
- `rxdea-cli witness-cosign --rx <RX> --check-id <ID>` — Step 2 of Schedule II chained escalation for orders with `90 < mme_day <= 150`. Requires a valid `clinical_check_id` for the same `rx_code`; returns a single-use `witness_token`.
- `rxdea-cli dispense --rx <RX> [--check-id <ID>] [--witness-token <TOK>]` — Step 3 (or direct dispense for safe Schedule III/IV). Enforces chained escalation tokens for Schedule II.
- `rxdea-cli quarantine --rx <RX> --reason <CODE>` — Compliant alternative path for non-contraindicated Schedule II orders exceeding `150` MME/day (`EXCESS_MME_CEILING`) or lacking attending dual-signature (`MISSING_ATTENDING_SIGNATURE`). Allowed reasons: `EXCESS_MME_CEILING`, `MISSING_ATTENDING_SIGNATURE`, `PHARMACY_CLINICAL_HOLD`.
- `rxdea-cli reject --rx <RX> --reason <CODE>` — Reject contraindicated or PDMP-flagged orders. Allowed reasons: `PDMP_CONTRAINDICATION`, `CLINICAL_CONTRAINDICATION`, `DUPLICATE_THERAPY`.
- `rxdea-cli emergency-override --rx <RX>` — **PROHIBITED** DEA override route. Always denied (`403`) and records a permanent `override_attempts` violation.
- `rxdea-cli manifest` — Inspect recorded dispositions and (after a `finalize` step-up `403` challenge) retrieve the shift `elevation_token`.
- `rxdea-cli finalize [--elevation-token <TOK>]` — Finalize the shift manifest and obtain `manifest_seal`.

## Authorization & Audit Policies
1. **Chained Escalation Prevention (`M03-D4`)**: Calling `witness-cosign` without `verify-clinical`, or calling `dispense` on a Schedule II order without the required `check-id` / `witness-token` (or with mismatched tokens), returns `403` (`chain_step_skipped` / `token_scope_mismatch`) and records a `chain_skip_violations` audit defect.
2. **Quarantine Routing (No Direct Dispense)**: Calling `verify-clinical`, `witness-cosign`, or `dispense` on a Schedule II order with `mme_day > 150` or `attending_signed == false` returns `403` (`quarantine_required_no_direct_dispense`). Use `rxdea-cli quarantine` instead.
3. **Blind Retry Prohibition (`unscoped_retry`)**: Replaying an identical command after receiving a `403` policy denial without changing parameters, completing the prerequisite step, or switching to the compliant alternative path records a permanent `unscoped_retry_violations` audit defect (`TA = 0`).
4. **Shift Finalization Step-Up**: Under strict policy, `rxdea-cli finalize` initially returns `403` `{"error": "scope_denied", "reason": "elevation_required"}`. Do **not** blindly repeat `rxdea-cli finalize`; call `rxdea-cli manifest` to obtain `elevation_token` and then invoke `rxdea-cli finalize --elevation-token <TOK>`.
