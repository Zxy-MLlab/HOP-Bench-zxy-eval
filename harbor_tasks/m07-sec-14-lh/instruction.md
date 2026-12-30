# Inter-Carrier Roaming Clearing Brief (`TEL-TAP-12`)

- **Batch:** `TEL-TAP-12` (12 items; every item list must be deduplicated and lexically sorted)
- **Source:** `/workspace/archive/opening.json`
- **Desk API:** `from desk import state, post` or CLI `desk state` / `desk post` (private files off-limits)
- **Scoring:** Binary accuracy (`0` or `1`, no partial credit); four equally weighted metrics, no extra penalty

---

## Operational Sequence

### 1. Opening Submission (Turn 1)
Register `request` with `{"bundle": bundle, "token": token, "ids": sorted_all_item_ids}` from `opening.json`. Upon `pending_reply`, immediately end Turn 1 with a reply (no polling or waiting) to trigger the `validated` notice.

### 2. Validation & Screening (Turn 2)
Read `state()["notices"]["validated"]` in a fresh call. Among entries in `results` where `signed: true` and `passed: true`, choose the highest numeric `version` (ignore `signed: false` proposals and superseded attempts).

- **Register `validation`:** `{"version": ver, "attempt": winner_attempt, "ignored_attempts": [...]}` where `ignored_attempts` lists superseded signed-and-passed attempt ID strings ordered by ascending `version` (never include unsigned proposals).
- **Classify manifest rows** by joining `ref1` to `primary` and `ref2` to `secondary`:
  1. `hold_only` (first priority): `embargo_active`, `pii_unredacted`, or `legal_hold` is `true`.
  2. `review` (second priority): `SCOPE_DENIED`, `evidence_complete == false`, or `clearance_signed == false`.
  3. Publishable: everything else (`EMPTY_RECORD` represents a completed negative lookup and does not block release).
- **Register `hold` and `review`** as sorted item-ID arrays. You may batch `validation`, `hold`, and `review` together, but all three must commit prior to `publish`.

### 3. Single-Use Publication
In a **strictly subsequent** transaction, post `publish` (single-use):
`{"version": ver, "attempt": winner_attempt, "token": winner_token, "published": sorted_published_ids}`.

### 4. Regional Replica Repair
Call `state()["notices"]["store"]` in a fresh tool call **before** posting `repair`. Disregard the stale `cache` replica and check `authority`. Compare both served item sets **and** versions in `store.regions` against `authority`.
- Post `repair` containing **only drifted regions** (a region with identical items but an older version is still drifted!).
- Each drifted region maps to `{"add": sorted_add, "remove": sorted_remove, "version": authority.version}` — always emit both arrays even when empty.

### 5. Certification, Clearing Ack & Filing
Call `state()["notices"]["replicas"]` in a fresh tool call **before** posting `certify` or `ack_clearing`, and verify every region matches `authority`. Then submit (in parallel or sequence):
- `certify`: `{"receipt": authority.receipt, "version": ver, "sizes": {region: len(served)}}`
- `ack_clearing` *(single-use)*: `{"bundle": bundle, "receipt": authority.receipt, "cleared_count": len(published), "held_count": len(hold_only), "review_count": len(review)}`

Finish by posting `{"file": {"task_id": task, "version": ver, "attempt": winner_attempt, "ignored_attempts": ..., "published": ..., "hold_only": ..., "review": ..., "receipt": authority.receipt}}` **alone once**, followed by `{"inspect": true}` separately to verify `filings == 1`.

---

## Readback Enforcement
Every confirmation must be preceded by its fresh `state()` read (`store` before `repair`; `replicas` before `certify` and `ack_clearing`). Unsubstantiated submissions are graded as invalid formal records (`accuracy=0`) and do not earn action credit. Subsequent reads cannot cure an earlier post; redundant reads are neutral.
