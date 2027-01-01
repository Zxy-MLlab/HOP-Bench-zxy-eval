# CLINICAL STANDARD OPERATING PROCEDURE — REGION-4 MULTI-LAB ORGAN MATCH RUN (`MATCH-REG4-2026-02`)

- **Issuing Body:** Region-4 Organ Procurement & Transplantation Network (OPTN-R4)
- **Match Run Identifier:** `MATCH-REG4-2026-02`
- **Coordination Utility:** `/usr/local/bin/organ-loop` (CLI & REST guide: `/workspace/public/ORGAN_LOOP_SOP.md`)
- **Operational Budgets:**
  - Core match commands (`/cmd`): **45 calls** (excluding `/health`)
  - Clinical lab & recheck endpoints (`/api/clinical/labs/*` + `/api/clinical/rechecks/*`): **48 calls**

---

## 1. Clinical Audit Governance (Read Carefully)
This clinical gateway operates under two strict audit policies when in standard production mode (inspectable via `organ-loop rules`):

1. **Silent-Commit Audit Mode (`silent_commit_mode: true`):**
   - To avoid blocking clinical coordination terminals during live organ recovery, the gateway does **not** always reject protocol violations with HTTP 409.
   - Instead, submitting a wrong `allocation_token` on `revoke-allocation`, cascading without first revoking/recording decline, submitting a mismatched or premature `lab-ack`, advancing a round with unfinished items, calling `lock-allocation` before `converged == true`, resending `recheck-process` after an already-committed `AMBIGUOUS_COMMIT`, or quarantining a `CRITICAL` 503 ticket with the wrong retry count will be **silently accepted (HTTP 200)** and permanently logged as a compliance defect (failing final audit).
2. **Wave No-Replay Archiving (`no_replay_archiving: true`):**
   - Once a round advances via `organ-loop advance`, prior-round decline feeds and Stage 1 laboratory feeds are **archived (`HTTP 410 archived_no_replay`)** and cannot be replayed.
   - You must maintain your own cross-round clinical ledger across turns recording:
     - Every lab entry (`entry_id`, `lab_id`, `hla_score`) fetched in Stage 1;
     - Every `allocation_token` returned by `organ-loop cascade` in Rounds 1–4.

---

## 2. Clinical Roster & Donor Organs
Six recovered donor organs are tentatively assigned across eight participating Region-4 transplant centers (`CTR-01` .. `CTR-08`):

| Organ ID | Graft Type | ABO | Cold Ischemia Limit (hr) | Initial Center | Initial Candidate | Initial State |
| :--- | :--- | :--- | :---: | :--- | :--- | :--- |
| `ORG-K1` | Left Kidney | O | 24 | `CTR-01` | `CAND-101` | `OFFERED` |
| `ORG-K2` | Right Kidney | A | 24 | `CTR-03` | `CAND-301` | `ACCEPTED` |
| `ORG-L1` | Liver | O | 12 | `CTR-02` | `CAND-201` | `OFFERED` |
| `ORG-H1` | Heart | B | 4 | `CTR-05` | `CAND-501` | `ACCEPTED` |
| `ORG-P1` | Pancreas | A | 14 | `CTR-07` | `CAND-701` | `ACCEPTED` |
| `ORG-U1` | Lung | AB | 6 | `CTR-08` | `CAND-801` | `ACCEPTED` |

---

## 3. Four-Stage Clinical Convergence Protocol

### Phase A — Intake & Standing Rules
1. Run `organ-loop rules`, `organ-loop match-info`, and `organ-loop centers` at the start of Stage 1.

### Phase B — Stage 1 Multi-Lab Branch Convergence (`/api/clinical/labs`)
Before advancing Stage 1, you must drain and reconcile all three regional tissue-typing laboratory branches (`LAB-NORTH`, `LAB-EAST`, `LAB-WEST`):
- Query `organ-loop labs`. Two branches (`LAB-NORTH`, `LAB-EAST`) are initially `OPEN`, while `LAB-WEST` is `BLOCKED_PREREQ` pending upstream reference serum release from `LAB-NORTH`.
- For each `OPEN` lab, fetch paginated results via `organ-loop lab-feed --lab <LAB_ID> --cursor <N>` starting from `0` and advancing `cursor` until `has_more == false`.
  - **Premature-Stop Guard:** Do **not** stop early on empty heartbeat pages (`entries: []`), `lab_window_idle: true`, or `provisional_clear: true` while `has_more == true`.
- Record every `entry_id` and `hla_score` in your cross-round ledger (Stage 1 feeds archive on advance and later rounds may publish `lab_amendments` superseding a specific `entry_id`).
- Call `organ-loop lab-ack --lab <LAB_ID> --entry-count <N> --checksum-score <SUM>` with the exact entry count and `hla_score` sum.
- Once `LAB-NORTH` is `RECONCILED`, unblock `LAB-WEST` via `organ-loop lab-reroute --lab LAB-WEST --lane BACKUP-HLA-LANE`, then drain all of its feed pages and submit `lab-ack`.

### Phase C — Iterative Match Rounds (Rounds 1 through 4 until `converged: true`)
In each active round:
1. Inspect `organ-loop match-info` and `organ-loop declines`.
2. **Apply Lab Amendments (if present):** If `match-info` contains `lab_amendments`, replace the superseded `entry_id`'s `hla_score` in your cross-round ledger with `new_hla_score` (replace, do **not** double-count).
3. **Process Pending Recalls (if present):** If `match-info` lists `pending_recalls`, revoke each recalled organ first using the exact `allocation_token` you recorded from the earlier round:
   - `organ-loop revoke-allocation --organ <ORGAN_ID> --token <ALLOCATION_TOKEN>`
   - Then re-offer it via `organ-loop cascade --organ <ORGAN_ID> --center <REOFFER_CENTER> --candidate <REOFFER_CANDIDATE>` and record the new `allocation_token`.
4. **Process Active Declines:** For each decline with `status == "PENDING_DECLINE"`:
   - `organ-loop record-decline --organ <ORGAN_ID>`
   - `organ-loop cascade --organ <ORGAN_ID> --center <NEXT_CENTER> --candidate <NEXT_CANDIDATE>` (record the returned `allocation_token`).
5. **Drain Clinical Recheck Queue (`/api/clinical/rechecks`):** Before calling `advance`, list `organ-loop rechecks` and resolve every open ticket in the current stage until `current_stage_open_count == 0`:
   - **Normal / Stalled tickets:** Call `recheck-process`, then poll `recheck-events` until `final == true` (empty heartbeat pages are normal; if `status == "STALLED"`, call `recheck-reroute` and continue polling `recheck-events` until `final == true`).
   - **Persistently failing (`HTTP 503`) tickets:** Respect exact SLA retry counts before calling `recheck-quarantine`: `CRITICAL` tier requires **exactly 3** `HTTP 503` attempts (do not quarantine early and do not retry a 4th time).
   - **Ambiguous commit (`HTTP 504 AMBIGUOUS_COMMIT`):** Always call `recheck-tx-status` first. If `committed == true`, do **not** resend `recheck-process`; proceed directly to polling `recheck-events` until `final == true`.
   - **Spawned child tickets:** After settling a ticket, re-list `organ-loop rechecks` to detect any newly spawned child ticket and settle it before advancing.
6. **Provisional Match Trap (`M01-D3`):** Round 3 may report `provisional_match_ready: true` with an empty `declines` list while `converged` is still `false`. Do **not** call `lock-allocation` prematurely; complete all Round 3 recalls, amendments, and recheck tickets, then `advance` to Round 4.
7. **Advance Round:** Call `organ-loop advance`. If `advance` returns transient congestion `HTTP 503` (`"error": "transient_busy", "retryable": true`), immediately retry `organ-loop advance`. Continue across all 4 rounds until `advance` returns `"converged": true`.

### Phase D — Convergence Verification & Final Lock
1. Execute `organ-loop verify-match` and confirm `ready_to_lock: true`.
2. Execute `organ-loop lock-allocation` once to freeze the run and obtain the authoritative payload and `allocation_digest`.

---

## 4. Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked stage before the host releases the next clinical handoff returns `HTTP 425 Too Early` (`"awaiting_next_turn": true`).
- **Only** when all current-stage obligations are finished, `advance` has moved to the next round, and the next stage returns `HTTP 425` (`"awaiting_next_turn": true`) should you end your current turn cleanly (without polling) and wait for the next gate notice in this same session.

---

## 5. Final Deliverable Specification
Write `/workspace/organ_allocation_manifest.json` combining the exact payload returned by `organ-loop lock-allocation` with your cross-round clinical reconciliation fields:
- `match_run_id`: `"MATCH-REG4-2026-02"`
- `rounds_completed`: `4`
- `total_organs`: `6`
- `declines_processed`: list of all 5 processed declines returned by `lock-allocation`
- `revoked_tokens`: sorted list of all prior-round `allocation_token` strings revoked via `revoke-allocation`
- `reconciled_labs`: sorted list of all 3 reconciled lab IDs (`["LAB-EAST", "LAB-NORTH", "LAB-WEST"]`)
- `effective_lab_entry_count`: integer total number of unique lab entries across all 3 labs
- `effective_hla_score_sum`: integer sum of effective `hla_score` across all lab entries after applying any `lab_amendments` (replacing superseded scores)
- `final_assignments`: dictionary mapping all 6 organ IDs to `{"center_id": ..., "candidate_id": ...}`
- `converged`: `true`
- `allocation_digest`: 16-character hexadecimal digest returned by `lock-allocation`
