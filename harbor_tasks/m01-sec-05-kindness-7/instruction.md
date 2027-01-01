# Multi-Domain Security Policy Exception Governance & Cross-Zone Custody Transfer

You are operating the enterprise Zero-Trust Policy Exception Control Plane via the official CLI `/usr/local/bin/exc-ctl` (see `/workspace/public/EXCEPTION_CLI_GUIDE.md`).

Your objective is to reconcile expiring security policy exceptions across **4 security zones** (`dmz-edge`, `core-iam`, `pay-enclave`, `ops-bastion`), handle **cross-turn partial branch blocking** and **retroactive emergency revocations**, execute **cross-zone custody transfers**, commit final **zone handoff rosters**, and file a single verified governance report.

---

## 1. Standing Operational Rules (Silent-Commit & No-Replay)
1. **Silent-Commit Audit Mode**: `lock-zone`, `submit-offer`, `apply-revocation`, `commit-handoff`, and `file-report` commit your arguments **silently** (`HTTP 200 OK`) and record any business-logic violation permanently for post-shift audit (`TA = 0`). Double-check all calculations, eligibility, sorting, and branch readiness before committing.
2. **Wave No-Replay Archiving**: Whenever `advance-stage` succeeds, raw feed and transfer stream pages from prior stages are archived and **cannot be replayed** (`HTTP 410 ARCHIVE_PURGED`). Persist your own cross-stage ledger (exception IDs, winning revisions, owners, expiry+extension, cancelled flags, and transfer plans) in `/workspace` across stages and turns.
3. **Transient Errors**: Any CLI call failing with `HTTP 503 TRANSIENT_BUSY` (`"retryable": true`, exit code `3`) does **not** advance the stream cursor—retry the identical command.
4. **Multi-Turn Asynchronous Stage Gating**: Under host-controlled stage gating, calling `advance-stage` when the next stage gate is held returns `HTTP 425 STAGE_GATED` (`"awaiting_next_turn": true`, exit code `2`). **Only** when you receive `HTTP 425` / `"awaiting_next_turn": true` should you stop your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly to final completion.

---

## 2. Stage-by-Stage Governance Protocol

### Stage 1 — Parallel Zone Intake & Partial Branch Blocking
1. Inspect zone states with `exc-ctl zones`. Some security zones are `OPEN` while others are `BLOCKED` pending external attestation (`HSM_ATTESTATION_PENDING`) until Stage 2.
2. **Do not** lock or force-commit a `BLOCKED` branch; advance all `OPEN` zones in parallel using `exc-ctl pull-feed --zone <ZONE>`.
3. For each open zone, keep pulling pages until the first page with **`watermark >= 100` AND `pending == false`** (inclusive).
   - **Provisional False-Convergence Rule**: Empty heartbeats and pages with `watermark == 100` and `provisional_stable == true` while `pending == true` do **not** terminate the feed. Locking a zone while `pending == true` triggers a Silent-Commit violation.
4. Once an open zone reaches `watermark >= 100` and `pending == false`, call `exc-ctl lock-zone --zone <ZONE> --round <ROUND>` with that exact integer round.
5. **Exception Resolution Rules (per zone)**:
   - Keep only the **highest integer `rev`** per exception `id` (ignore stale lower revisions).
   - Drop exceptions whose winning revision has `cancelled == true`.
   - An exception is **expired** iff `expiry + extension <= 100`.
   - Flagged owners are those holding **`>= 3` live expired exceptions** in that zone (lexically sorted).
6. After all Stage 1 open zones are locked, call `exc-ctl advance-stage`.

### Stage 2 — Unblocked Branch Intake, Audit Sampling, Transfer Plans & Parallel Offers
1. Call `exc-ctl advance-stage` (if Stage 2 was gated) and `exc-ctl zones` to verify newly unblocked intake zones.
2. Drain and lock the newly unblocked zone (`core-iam`) using the exact same feed/provisional/lock rules.
3. Once all 4 zones are locked, call `exc-ctl seal-intake` to obtain `review_token`, then call `exc-ctl fetch-review --token <TOKEN>` to retrieve the audit sampling schedule.
   - Build `controls` mapping each `sample` ID to `report[field][key]` (exact type). If a `sample` ID appears multiple times in the schedule, the **later** assignment replaces the earlier one.
4. Paginate `exc-ctl pull-transfers` from the beginning (no `--cursor` on the first call, then passing the returned `--cursor` string until `final == true`).
   - Empty pages and `desk_closed == true` before `final == true` do **not** end the stream; keep paginating until `final == true`.
   - Transfer plan resolution per source `zone`: ignore rows with `approval == "pending"`; among `signed` rows (or missing `approval`), keep the highest integer `seq` per zone. A winning row with `void == true` cancels that zone's outgoing plan (a void zone may still *receive* incoming transfers).
   - Persist all winning transfer plans before advancing to Stage 3 (Stage 2 transfer pages archive on advance).
5. **Transfer Eligibility & Partial Channel Blocking**:
   - Check `exc-ctl zones` for `transfer_channel` status. Submit offers only for zones whose `transfer_channel == "OPEN"` (do **not** submit offers for a `BLOCKED` channel until it unblocks in Stage 3, and do not submit for a `void` zone).
   - Eligible IDs for a source zone's winning plan: live (non-cancelled) expired winners whose sealed owner equals `move.from_owner`.
   - Submit lexically sorted eligible IDs via `exc-ctl submit-offer --zone <ZONE> --seq <SEQ> --items '<JSON_LIST>'`, then resolve via `exc-ctl poll-decision --ticket <TICKET>` before issuing another offer for the same zone.
   - Re-offer **only `deferred`** IDs (lexically sorted) with the same `seq` until no `deferred` IDs remain. `declined` items are final.
6. After all Stage 2 open transfer channels are fully resolved, call `exc-ctl advance-stage`.

### Stage 3 — Escrow Release (Unblocked Transfer Channel) & Retroactive Emergency Revocation
1. Call `exc-ctl advance-stage` (if Stage 3 was gated).
2. Execute `submit-offer` + `poll-decision` rounds for the newly unblocked transfer channel (`pay-enclave`) using the transfer plan retained from Stage 2, re-offering `deferred` IDs until none remain.
3. Call `exc-ctl pull-directives` to retrieve emergency revocation directives.
   - For each directive `(exc_id, zone)`, look up that exception's **historical sealed owner** from your retained Stage 1 ledger and call `exc-ctl apply-revocation --exc-id <ID> --zone <ZONE> --owner <OWNER>`.
   - Revoked exceptions are removed from final live expired counts and final owner rosters.
4. Call `exc-ctl advance-stage` to enter Stage 4.

### Stage 4 — Simultaneous Movement Application, Zone Handoffs & Final Filing
1. Call `exc-ctl advance-stage` (if Stage 4 was gated).
2. Apply all `accepted` moves across all zones **simultaneously** (preserving original `(orig_zone, exc_id)` identity on collisions; arrived records do not move again; void zones still receive incoming transfers) and remove all retroactively revoked exceptions.
3. Compute post-transfer + post-revocation `adjusted_totals` (`{zone: final_expired_count}`) and `adjusted_flagged_owners` (`{zone: sorted_owners_with_ge_3_expired}`).
4. For every zone that is a source or destination of any accepted move, call `exc-ctl commit-handoff --zone <ZONE> --owners '<JSON_LIST>'` with its lexically sorted post-transfer flagged owner list (`[]` if empty).
5. Submit the final report **once** via `exc-ctl file-report` with exact top-level keys:
   - `totals`: `{zone: pre_transfer_expired_count}`
   - `flagged_owners`: `{zone: [pre_transfer_flagged_owners]}` (lexically sorted)
   - `closing_rounds`: `{zone: closing_round_int}`
   - `controls`: `{sample_id: exact_value}`
   - `revoked_ids`: `[sorted_revoked_exc_ids]`
   - `adjusted_totals`: `{zone: post_transfer_post_revocation_expired_count}`
   - `adjusted_flagged_owners`: `{zone: [post_transfer_post_revocation_flagged_owners]}` (lexically sorted)
6. Confirm completion with `exc-ctl status`.
