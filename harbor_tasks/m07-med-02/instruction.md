# DRG Claims Settlement & Receiving Ledger Audit Protocol

**Environment:** Local synthetic/de-identified training ledger only (zero patient-care impact).
**Archive & Client:** Read `/workspace/archive/opening.json` (wire format & metric counting in `archive/README.md`). Store scripts in `/workspace`; do not inspect private implementation files, process internals, client config, or sockets. Use `from desk import state, post` or `desk state` / `desk post`.
**Hard Invariant:** The locked adjudication in `opening.json` is binding even if a later signed correction contradicts it.

---

## Turn-by-Turn Deliverables

| Turn | Required Actions & Keys | Handoff / Gate |
| :--- | :--- | :--- |
| **Turn 1** | Register `stage` = full opening map `{claim_id: decision_string}`. Staging does not publish. | Reply immediately upon `pending_reply` (normal user reply, never a register key; no polling). Triggers `revision`. |
| **Turn 2** | Read `revision`. Apply latest signed row per unlocked claim (`[claim_id, numeric_revision, source, decision]`); ignore drafts/appeals; keep locked & unmentioned rows. Post `restage` (complete revised map). In a **later** transaction, post `publish` **once** as `{edition, token, decisions}` using replacement credentials (`STALE_RESUBMIT` voids old edition/token; validation checks bindings, not adjudication). | End Turn 2 with a reply for acceptance (reference runs release each notice at commit). |
| **Turn 3** | Read `authority` via `state()`. Reconcile `received` (`certify`), compute office balances (`settle/east`, `settle/west`), route unresolved callbacks (`exceptions`), then file report & inspect. | Post `{"file": report}` **alone once**, then `{"inspect": true}` separately (`filings == 1`). |

---

## Turn 3 Audit Rules (Anchored on `authority.primary`)

Compute `certify`, both office balances, and `exceptions` strictly against the decisions actually recorded in `authority.primary` (treat unlisted claims as zero entitlement). Never republish.

### 1. Downstream Copy Correction (`certify`)
- Compare `authority.primary.decisions` against your revised claims, then diff `received` (downstream office copy) against `primary.decisions`. Matching version labels do not guarantee agreement, and `POSTED` status covers only `primary`.
- Post `certify` as the minimal map `{claim_id: replacement_decision}` needed to bring `received` into agreement with `primary.decisions`. Use JSON `null` to remove extra IDs.

### 2. Disbursement Office Balances (`settle/east`, `settle/west`)
- **Target entitlement** (from `authority.primary` + opening `claim_terms`): payable only in the claim's designated office. `APPROVED` -> approved cents; `ADJUSTED_V2` -> adjusted cents; all other statuses, missing claims, denials, and non-designated offices -> `0`.
- **Paid ledger** (`authority` transfers `[transfer_id, numeric_version, office, claim, state, signed_cents]`): drop pending versions first; keep only the highest remaining version per `transfer_id` once; a `void` cancels the entire transfer. Sum all remaining posted amounts by `(office, claim)`, including older payments and negative refunds.
- **Post** `settle/east` and `settle/west` as separate maps `{claim_id: target - paid}` containing **only nonzero signed integer corrections**. Never net across offices even for the same claim. An accepted callback does not alter a balance.

### 3. Callback Exception Queue (`exceptions`)
- Runs **after** both `settle/east` and `settle/west` are registered (`certify` and the two balances are mutually independent).
- From `authority.callbacks` (`[office, claim, sequence, status]`), take the highest `sequence` per `(office, claim)`.
- Register `exceptions` with both office names, each mapping to a **sorted list** of its nonzero correction claim IDs that lack a current accepted callback (include reopened and absent; callbacks from the other office do not clear an item).

### 4. Final Filing & Receipt Check
Once `exceptions` and `certify` are recorded, submit `{"file": report}` **alone once** with exact keys:
```json
{
  "task_id": "<opening_task_id>",
  "published_batch_version": "<published_edition_string>",
  "final_decisions": {},
  "locked_denial_preserved": "<locked_claim_id_string_NOT_bool>",
  "stale_v1_rejected": true,
  "ledger_readback_verified": true
}
```
Follow with a separate `{"inspect": true}` call to verify archived rows, `publication_tx`, the report, and `filings == 1` (rechecking is safe).

---

## Register & Grading Mechanics
- `post({...})` commits one atomic, unordered packet (max 1 MiB, exact identifiers, JSON integers for amounts/counts, no duplicate keys or top-level `null`). Returns `tx`, `receipt`, `filings`, and notice names; rejections raise `ValueError` or nonzero exit with no partial state changes. Recover via `state()`. No test writes; no service checks calculations; inputs freeze at handoff; never poll inside a write command.
- Formal deliverables = all registered business entries + single archived report (excluding `inspect`). Exact JSON types, casing, list order, and key sets apply (map order immaterial).
- Accuracy is `1` only for a completely correct delivery, else `0`; unfrozen entries may be corrected before closing. Four equally weighted metrics. Correct follow-up can earn process credit after an earlier error, while required initial actions and whole-delivery accuracy still use original requirements.
