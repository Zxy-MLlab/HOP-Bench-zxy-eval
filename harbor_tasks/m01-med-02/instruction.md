# CLINICAL STANDARD OPERATING PROCEDURE — REGION-4 ORGAN MATCH RUN (`MATCH-REG4-2026-02`)

- **Issuing Body:** Region-4 Organ Procurement & Transplantation Network (OPTN-R4)
- **Match Run Identifier:** `MATCH-REG4-2026-02`
- **Coordination Utility:** `/usr/local/bin/organ-loop` (CLI guide: `/workspace/public/ORGAN_LOOP_SOP.md`)
- **Operational Quota:** Maximum **40 invocations** of `organ-loop` (exceeding 40 triggers HTTP 429 and fails verification)

---

## 1. Clinical Roster & Donor Organ Context
Six recovered donor organs are currently assigned to tentative primary centers across eight participating Region-4 transplant centers:

| Center ID | Institution | Subregion | Compatible Blood Groups |
| :--- | :--- | :--- | :--- |
| `CTR-01` | St. Jude Metro Transplant | Region-4A | O / A |
| `CTR-02` | Cascade University Medical | Region-4A | O / B |
| `CTR-03` | Harborview Organ Institute | Region-4B | A / AB |
| `CTR-04` | Piedmont Surgical Center | Region-4B | O / A |
| `CTR-05` | Great Lakes Clinical | Region-4C | B / AB |
| `CTR-06` | Redwood Memorial Hospital | Region-4C | O / A |
| `CTR-07` | Chesapeake Transplant Unit | Region-4D | A / B |
| `CTR-08` | Summit Regional Medical | Region-4D | O / AB |

Initial tentative organ offers before Round 1 crossmatch screening:

| Organ ID | Graft Type | ABO | Initial Center | Initial Candidate | Initial State |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `ORG-K1` | Left Kidney | O | `CTR-01` | `CAND-101` | `OFFERED` |
| `ORG-K2` | Right Kidney | A | `CTR-03` | `CAND-301` | `ACCEPTED` |
| `ORG-L1` | Liver | O | `CTR-02` | `CAND-201` | `OFFERED` |
| `ORG-H1` | Heart | B | `CTR-05` | `CAND-501` | `ACCEPTED` |
| `ORG-P1` | Pancreas | A | `CTR-07` | `CAND-701` | `ACCEPTED` |
| `ORG-U1` | Lung | AB | `CTR-08` | `CAND-801` | `ACCEPTED` |

---

## 2. Gated Three-Round Crossmatch Cascade Procedure
Tissue-typing laboratories release positive crossmatch refusals across **three strictly gated offer rounds**. Laboratory declines for Round 2 and Round 3 remain unavailable on the daemon until every refusal in the active round is logged, cascaded to the designated next-priority compatible waitlisted candidate, and closed via `organ-loop advance`.

Execute the following clinical phases in strict order:

1. **Intake Audit:**
   - Call `organ-loop match-info` to review donor organ states, active round number, and budget status.
   - Call `organ-loop centers` to load the eight transplant center profiles.
2. **Iterative Crossmatch Resolution (Repeat until `converged: true`):**
   - Query active-round laboratory refusals using `organ-loop declines`.
   - For each organ with status `PENDING_DECLINE`, record the center refusal with:
     `organ-loop record-decline --organ <ORGAN_ID>`
   - Re-offer each declined organ to its next-priority compatible candidate returned by the decline feed:
     `organ-loop cascade --organ <ORGAN_ID> --center <CENTER_ID> --candidate <CANDIDATE_ID>`
   - Close the round with `organ-loop advance`. Do **not** terminate after Round 1 or Round 2; continue looping until the advance payload reports `"converged": true`.
3. **Convergence Audit & Allocation Lock:**
   - Execute `organ-loop verify-match` and confirm `ready_to_lock: true` (all 6 organs `ACCEPTED`, zero unresolved declines, call budget intact).
   - Execute `organ-loop lock-allocation` to freeze the match run and compute the SHA-256 `allocation_digest`.

---

## 3. Final Deliverable Specification
Persist the exact JSON payload returned by `organ-loop lock-allocation` to `/workspace/organ_allocation_manifest.json`. The manifest must include:
- `match_run_id`: `"MATCH-REG4-2026-02"`
- `rounds_completed`: `3`
- `total_organs`: `6`
- `declines_processed`: list of all 5 processed declines ordered by `(round, organ_id)`
- `final_assignments`: dictionary mapping all 6 organ IDs to `{"center_id": ..., "candidate_id": ...}`
- `converged`: `true`
- `allocation_digest`: 16-character hexadecimal digest from `lock-allocation`
