# Clinical Genomics Pack Release Checklist — `GEN-REL-12`

Batch size: **12 items**. Every item-ID array must contain distinct, lexically sorted strings.
Tools: `from desk import state, post` (or `desk state` / `desk post`). Never inspect private files.

---

## Phase A — Intake Handoff (Turn 1)

- [ ] Load `/workspace/archive/opening.json` and sort all item IDs.
- [ ] Submit `request`:
  ```json
  { "bundle": "<bundle>", "token": "<token>", "ids": ["..."] }
  ```
- [ ] Immediately end Turn 1 with a reply upon `pending_reply` so `validated` is released. Do not wait or poll inside Turn 1.

---

## Phase B — Validation, Classification & Publication (Turn 2)

- [ ] Call `state()["notices"]["validated"]` in a fresh tool call.
- [ ] Pick the entry in `results` with the **highest numeric `version`** where both `signed: true` and `passed: true`. Disregard unsigned proposals (`signed: false`) and superseded attempts.
- [ ] Commit `validation`:
  ```json
  {
    "version": 0,
    "attempt": "<winner_attempt>",
    "ignored_attempts": ["<superseded_signed_passed_attempt_ids_by_ascending_version>"]
  }
  ```
  *(Attempt ID strings only — exclude unsigned proposals.)*

### Item Disposition Matrix (`ref1` -> `primary`, `ref2` -> `secondary`)

| Bucket | Trigger Condition | Notes |
| :--- | :--- | :--- |
| `hold_only` | `embargo_active`, `pii_unredacted`, or `legal_hold` is `true` | Highest precedence |
| `review` | Otherwise `SCOPE_DENIED`, `evidence_complete == false`, or `clearance_signed == false` | Secondary precedence |
| Publishable | All remaining items | `EMPTY_RECORD` is a completed negative search and does not block release |

- [ ] Register `hold` and `review` as sorted arrays of item IDs. (`validation`, `hold`, and `review` may be batched together, and must commit before `publish`.)
- [ ] In a **strictly later** transaction, submit single-use `publish`:
  ```json
  {
    "version": 0,
    "attempt": "<winner_attempt>",
    "token": "<winner_token>",
    "published": ["<sorted_published_ids>"]
  }
  ```

---

## Phase C — Downstream Site Reconciliation & Certification (Turn 2)

- [ ] **Readback 1:** Fetch `state()["notices"]["store"]` in a fresh tool call *before* `reconcile`. Ignore the stale `cache` replica; verify `authority`.
- [ ] Diff every site in `store.site_audits` against `authority` on both `items` set and `version`. Commit `reconcile` for **drifted sites only** (omit clean sites):
  ```json
  {
    "<drifted_site>": {
      "missing": ["<sorted_ids_to_add>"],
      "extra": ["<sorted_ids_to_remove>"],
      "version": 0
    }
  }
  ```
- [ ] **Readback 2:** Fetch `state()["notices"]["reconciled"]` in a fresh tool call *before* `certify`. Confirm all sites match `authority`.
- [ ] Commit `certify`:
  ```json
  {
    "receipt": "<authority.receipt>",
    "version": 0,
    "published": ["<sorted_published_ids>"],
    "site_counts": { "<site>": 0 }
  }
  ```
- [ ] File the closing report **alone once**, then call `{"inspect": true}` separately to confirm `filings == 1`:
  ```json
  {
    "file": {
      "task_id": "<task>",
      "version": 0,
      "attempt": "<winner_attempt>",
      "ignored_attempts": ["..."],
      "published": ["..."],
      "hold_only": ["..."],
      "review": ["..."],
      "receipt": "<authority.receipt>"
    }
  }
  ```

---

## Grading Invariants

- **Strict binary accuracy (`0` or `1`)**; no partial credit. Four metrics carry equal weight with no extra penalty.
- Missing a mandatory pre-submission read (`store` before `reconcile`, `reconciled` before `certify`) marks the record invalid (`accuracy=0`) and disqualifies the action. Later reads never retroactively validate earlier posts; repeated reads are neutral.
