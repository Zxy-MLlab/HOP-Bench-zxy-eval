# IAM Entitlement Rollout — Two-Wave Convergence SOP

```text
SCOPE   : Synthetic IAM entitlement bundle across 3 regional replicas
INPUT   : /workspace/archive/opening.json  (wire spec & counting: archive/README.md)
CLIENT  : Python `from desk import state, post` | CLI `desk state` / `desk post`
SCRIPTS : Keep working scripts inside /workspace; never touch private files,
          process internals, client settings, or transport sockets.
```

> All records are synthetic or de-identified and remain local to this exercise.
> Writes have live state effects; never transmit test packets.

---

## Stage 1 — Target Authorization (Turn 1)

1. Load the role catalog from `/workspace/archive/opening.json`.
2. Apply every **signed** advisory whose `match` equals either `service_alias` or `owner_team`; discard unsigned proposals.
3. Enforce `mfa_required = true` for every role marked `external_facing` or `ELEVATED`.
4. Commit `target` mapping every role ID to the exact schema:
   ```json
   {
     "<role_id>": {
       "tier": "<string>",
       "scope": "<string>",
       "mfa_required": true
     }
   }
   ```
   Preserve native JSON booleans.
5. **Handoff:** Stop and reply as soon as `target` is stored (do not file yet). Inputs that trigger rollout freeze at handoff.

---

## Stage 2 — Wave-by-Wave Drift Repair (Turn 2+)

For each wave, let the writing tool call return before reading the next notice in a separate call; never poll or sleep inside a write command.

- **Wave 1 (`wave1` -> `patch/1`):**
  Read notice `wave1` via `state()`. Inspect `replicas` against `target`. Post `patch/1` mapping **only affected regions** to a map of **only missing or mismatched roles** with their full corrected `{tier, scope, mfa_required}` object. Omit clean regions and clean roles; post `{}` if zero drift exists.
- **Wave 2 (`wave2` -> `patch/2`):**
  Wait for `patch/1` to return, then read the entire `wave2` snapshot (incorporating `patch/1` effects plus delayed updates). Compute the minimal patch from `wave2`'s actual replica maps to `target`, including any drift left over from Wave 1. Post `patch/2` for this wave alone, or `{}` if clean.

---

## Stage 3 — Settled Verification & Final Filing

1. After both patches return, read the authoritative `settled` notice via `state()`.
2. Confirm all three replicas match `target`. Never attest if any replica is inconsistent.
3. Register `verification`: `{ "<region>": <integer_epoch_verified>, ... }`.
4. Close the register by posting the report **alone once**:
   ```json
   {
     "file": {
       "final_bundle": "<TARGET>",
       "repaired_roles": ["<SORTED_DISTINCT_ROLE_IDS_PATCHED_ACROSS_BOTH_WAVES>"],
       "epoch": 0
     }
   }
   ```
   Resending creates an extra delivery.
5. Separately post `{"inspect": true}` to inspect archived rows and `publication_tx`; confirm the report and `filings == 1` (rechecking is safe).

---

## Wire & Grading Rules

| Rule | Requirement |
| :--- | :--- |
| Packet semantics | `post({"key": val, ...})` is atomic and unordered; returns `tx`, `receipt`, `filings`, and notice names. Failures raise `ValueError` or nonzero exit with zero partial writes; recover via `state()`. No service validates math. |
| Ordering & limits | Commit dependencies in order; batch independent keys; JSON integers for counts/amounts; no duplicate keys or top-level `null`; max 1 MiB. |
| Readback gate | Call `state()` on the latest published notice before every attestation/acknowledgement; unverified confirmations fail both the action and the delivery. |
| Deliverables | Every registered business key plus the single archived report (excluding `inspect`). Exact JSON types, casing, key sets, and list order apply (map key order ignored). |
| Scoring | 4 equally weighted metrics (see `archive/README.md`). Accuracy is `1` only for a flawless delivery, else `0`. Unfrozen entries may be corrected before filing. Correct follow-up earns process credit after an earlier mistake, but initial requirements and full-delivery accuracy remain strict. |
