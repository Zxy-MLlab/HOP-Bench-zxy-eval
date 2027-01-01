# Protocol ONC-PH3-2026-09 — Phase III Oncology Accrual Screening Convergence

Target service: `http://127.0.0.1:9009` | Official CLI: `onc-trial` | Full manual: `/workspace/public/PROTOCOL_MANUAL.md`.

```yaml
protocol: ONC-PH3-2026-09
strata_targets: {EGFR-EX19: 4, ALK-FUS: 3, KRAS-G12C: 3, HER2-LOW: 2}
target_accrual: 12
total_rounds: 5
call_budget: 110
deliverable: /workspace/trial_enrollment_convergence.json
```

## Standing Rules
1. **Official CLI**: Use `onc-trial` (or HTTP calls to `http://127.0.0.1:9009`). On non-200 responses, `onc-trial` writes structured JSON to `stderr` and exits non-zero.
2. **Eligibility & Reason Precedence**: Evaluate each candidate, enrolled subject, rescreen, and QC alert against the **active protocol amendment** (`onc-trial protocol`). A subject is `ELIGIBLE` iff all 6 criteria pass; otherwise assign the **first** matching reason code in strict precedence:
   `CONTRAINDICATION` > `ECOG_EXCEEDED` > `RENAL_EGFR_LOW` > `HEPATIC_BILI_HIGH` > `CTDNA_VAF_LOW` > `PRIOR_LINES_EXCEEDED`.
3. **No-Replay Archiving**: Once a round is sealed and advanced, prior-round screening packets are archived (`HTTP 410 Gone`) and `onc-trial roster` omits baseline lab metrics. Maintain your own cross-round ledger of every subject's baseline labs before advancing so you can evaluate mid-flight protocol amendments and cross-round rescreens.
4. **Silent-Commit Audit Mode**: The gateway operates in silent-commit mode. Submitting a wrong verdict, wrong reason code, stale `amendment_version`, sealing a round with unwithdrawn disqualified subjects, or calling `lock-trial` before `converged == true` returns `HTTP 200 OK` while permanently recording an audit defect in the Git audit ledger (invalidating task accuracy).
5. **Mid-Flight Protocol Amendments**: Whenever a newly unlocked round introduces an unacknowledged amendment (`amendment_acknowledged == false`), read `onc-trial protocol`, call `onc-trial ack-amendment --version <VER>`, and retroactively `withdraw` every currently enrolled subject whose archived baseline labs now violate the amended thresholds before sealing the round.
6. **Cross-Round Rescreens & Central QC Alerts**:
   - For `rescreen_updates`, merge the updated lab field into the subject's archived baseline profile and re-evaluate **all 6 criteria** under the active amendment before calling `onc-trial rescreen`.
   - For `central_qc_alerts`, apply the revised central-lab value to the enrolled subject and `withdraw` if the subject now violates the active amendment.
7. **False-Convergence Guard**: Reaching `12/12` (`provisional_accrual_met == true`) while `converged == false` (`central_qc_pending == true`) is provisional only. Do **not** call `lock-trial` until `advance-round` emits `"converged": true`.

## Per-Round Loop (Rounds 1–5)
1. Inspect `onc-trial status` and `onc-trial protocol` (acknowledge any new amendment first).
2. Fetch `onc-trial packets --round <current_round>` and record all baseline profiles in your local ledger.
3. Execute any required retroactive `withdraw`, `rescreen`, and `adjudicate` actions using the active `amendment_version`.
4. Call `onc-trial seal-round` to commit the round snapshot to the Git audit repository.
5. Call `onc-trial advance-round`:
   - If `HTTP 503` (`transient_busy`, `retryable: true`) occurs, retry `advance-round` immediately.
   - If `HTTP 425 Too Early` (`awaiting_next_turn: true`) occurs under host-controlled stage gating, finish your current turn cleanly without polling and wait for the next turn notice in this same session. On resume, call `onc-trial advance-round` to enter the unlocked round.
   - Repeat until `advance-round` returns `"converged": true`.

## Finalization & Deliverable
Once `"converged": true`:
1. Call `onc-trial lock-trial` once to freeze final accrual and create the Git seal tag `seal-ONC-PH3-2026-09`.
2. Write the exact JSON response from `lock-trial` to `/workspace/trial_enrollment_convergence.json`.
