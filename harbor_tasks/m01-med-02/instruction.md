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

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9006/api/organ/dispatches`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9006/api/organ/dispatches` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/organ/dispatches` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/organ/dispatches/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/organ/dispatches/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/organ/dispatches/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/organ/dispatches/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/organ/dispatches/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
