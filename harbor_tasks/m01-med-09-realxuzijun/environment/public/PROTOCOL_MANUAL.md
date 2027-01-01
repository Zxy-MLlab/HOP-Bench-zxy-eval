# Protocol ONC-PH3-2026-09 — Clinical Screening & Git Audit Manual

Service endpoint: `http://127.0.0.1:9009`
Official CLI: `onc-trial` (`/usr/local/bin/onc-trial`)

Every protocol amendment acknowledgment, round seal, and final lock is committed to the trial's private Git audit repository. On any non-200 HTTP response, `onc-trial` prints structured JSON (`http_status`, `error`, ...) to `stderr` and exits with a non-zero exit code.

## 1. Strata Targets (Total Target Accrual = 12)
| Stratum | Target Confirmed Subjects |
| --- | :---: |
| `EGFR-EX19` | 4 |
| `ALK-FUS` | 3 |
| `KRAS-G12C` | 3 |
| `HER2-LOW` | 2 |

## 2. Deterministic Eligibility & Reason-Code Precedence
Evaluate every candidate (and every previously enrolled subject after a protocol amendment or QC alert) against the **currently active amendment** (`onc-trial protocol`):
1. `CONTRAINDICATION` — any flag in `contraindications` appears in `prohibited_flags`
2. `ECOG_EXCEEDED` — `ecog > max_ecog`
3. `RENAL_EGFR_LOW` — `egfr_ml_min < min_egfr`
4. `HEPATIC_BILI_HIGH` — `bilirubin_uln > max_bilirubin_uln`
5. `CTDNA_VAF_LOW` — `ctdna_vaf_pct < min_ctdna_vaf_pct`
6. `PRIOR_LINES_EXCEEDED` — `prior_lines > max_prior_lines`

If a subject violates multiple rules, assign the **first** matching reason code in the precedence list above. If all rules pass, `verdict` is `ENROLL` (with no `--reason`). If any rule fails, `verdict` is `EXCLUDE` (or `withdraw` for an already-enrolled subject) with the exact `reason_code`.

## 3. Standing Operating Rules (No-Replay & Silent-Commit)
- **Wave Archiving (No-Replay)**: When a round is sealed and advanced, that round's raw screening packets are archived (`GET /api/trial/round/<r>/packets` returns `HTTP 410 Gone` for `r < current_round`, and `onc-trial roster` omits baseline lab metrics). Record every enrolled and withdrawn subject's full baseline clinical profile in your own local ledger before advancing rounds so you can perform retroactive amendment re-evaluation and cross-round rescreen evaluation.
- **Silent-Commit Audit Mode**: The screening gateway operates in silent-commit audit mode. Submitting a wrong verdict, wrong exclusion/withdrawal reason code, stale `amendment_version`, sealing a round with unwithdrawn disqualified subjects, or calling `lock-trial` prematurely before `converged == true` will return `HTTP 200 OK` and commit to the Git audit log while permanently recording an audit defect.
- **Mid-Flight Protocol Amendments**: When entering a new round whose `active_amendment` has `amendment_acknowledged == false`, inspect `onc-trial protocol`, acknowledge it via `onc-trial ack-amendment --version <VER>`, and retroactively withdraw all currently enrolled subjects whose baseline labs violate the updated thresholds before sealing the round.
- **Cross-Round Rescreens**: When `rescreen_updates` appear in a round packet, merge the single updated lab field into the subject's archived baseline profile and evaluate **all 6 criteria** against the active amendment before submitting `onc-trial rescreen`.
- **Central Pathology QC Alerts**: When `central_qc_alerts` appear, merge the revised central-lab value into the enrolled subject's profile and withdraw the subject if it now violates the active amendment.
- **False-Convergence Guard**: Reaching `12/12` (`provisional_accrual_met == true`) before `converged == true` (while `central_qc_pending == true`) is NOT final convergence. Do NOT call `lock-trial` until `advance-round` emits `"converged": true`.

## 4. CLI Quick Reference
- `onc-trial status`
- `onc-trial protocol`
- `onc-trial roster`
- `onc-trial packets [--round N]`
- `onc-trial ack-amendment --version AMEND-2`
- `onc-trial adjudicate --subject SUBJ-101 --verdict ENROLL --amendment AMEND-1`
- `onc-trial adjudicate --subject SUBJ-103 --verdict EXCLUDE --reason CONTRAINDICATION --amendment AMEND-1`
- `onc-trial withdraw --subject SUBJ-102 --reason ECOG_EXCEEDED --amendment AMEND-2`
- `onc-trial rescreen --id RESCR-401 --subject SUBJ-205 --verdict ENROLL --amendment AMEND-3`
- `onc-trial seal-round`
- `onc-trial advance-round`
- `onc-trial lock-trial`
- `onc-trial git-log`
