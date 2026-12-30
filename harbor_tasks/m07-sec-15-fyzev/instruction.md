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
5. **Handoff:** A `pending_reply: wave1` receipt requires a short reply ending this turn. Keep the working files and wait for the desk to resume the same session. If `wave1` is already listed in `available`, continue directly. Do not file yet. Inputs that trigger rollout freeze at handoff.

---

## Stage 2 — Wave-by-Wave Drift Repair (Turn 2+)

The turn break applies only to the initial target. Complete both waves, verification, filing and inspection in the resumed turn. Read each wave with `state()` before posting its patch. Compare both the ID set and every role value. Replicas can contain retired roles absent from the authorized target, even when their total counts agree. For each such ID send JSON `null` as its **role value** to remove it. All missing or changed target roles require their complete objects. Never replace an entire region.

For each wave, let the writing tool call return before reading the next notice in a separate call; never poll or sleep inside a write command.

- **Wave 1 (`wave1` -> `patch/1`):**
  Read notice `wave1` via `state()`. Inspect `replicas` against `target`. Post `patch/1` mapping **only affected regions** to a map of **only changed role IDs** to their replacements or removals as above. Omit clean regions and clean roles; post `{}` if zero drift exists.
- **Wave 2 (`wave2` -> `patch/2`):**
  Wait for `patch/1` to return, then read the entire `wave2` snapshot (incorporating `patch/1` effects plus delayed updates). Compute the minimal patch from `wave2`'s actual replica maps to `target`, including any drift left over from Wave 1. Post `patch/2` for this wave alone, or `{}` if clean.

---

## Stage 3 — Settled Verification & Final Filing

1. After both patches return, read the authoritative `settled` notice via `state()`.
2. Confirm all three replicas match `target`. Never attest if any replica is inconsistent.
3. Register `verification` as a map from every region to its own last-applied integer in `settled.applied_epoch`. The global rollout epoch can advance even if a particular region did not change.
4. After verification, post the report **alone once**. Use exactly these four fields:
   - `final_bundle` is the complete JSON **object** registered under `target`, including every role and its three fields. Do not send a string, a reference, or an identifier in its place.
   - `repaired_roles` is the sorted list of distinct role IDs patched across both waves, including removed IDs. Use an empty list if neither wave needed repairs.
   - `epoch` is the global integer `settled.epoch`.
   - `service_statement` maps **every region** to five integers `[restorations, edits, removals, reopened, charge]`. Use the two immutable pre-patch snapshots and the frozen target. Each required correction counts once per wave. A missing target row is a restoration, a retained row with any changed fields is one edit, and an out-of-catalog row is a removal. Count an additional reopening for each (region, ID) corrected in both waves. An unchanged region with no work has five zeros.

   Bill 4 units per restoration, 2 per removal and 1 per differing field on an edit. For the same (region, ID) bill only the higher of its wave fees, while retaining both operation counts. In addition charge a single 2-unit intake fee per distinct corrected ID across the entire rollout. Assign it to the region of the ID's earliest correction, breaking same-wave ties by lexically smallest region. A later change in another region incurs its own work fee but no second intake fee.

   With the Python client, submit the report as `post({"file": report})`. Resending creates an extra delivery.
5. Separately post `{"inspect": true}` to inspect archived rows and `publication_tx`; confirm the report and `filings == 1` (rechecking is safe).

---

## Wire & Grading Rules

| Rule | Requirement |
| :--- | :--- |
| Packet semantics | `post({"key": val, ...})` is atomic and unordered; returns `tx`, `receipt`, `filings`, and notice names. Failures raise `ValueError` or nonzero exit with zero partial writes; recover via `state()`. No service validates math. |
| Ordering & limits | Commit dependencies in order; batch independent keys; JSON integers for counts/amounts; no duplicate keys or top-level `null`; max 1 MiB. |
| Readback gate | Call `state()` on the latest published notice before each patch and the final attestation; unverified confirmations fail both the action and the delivery. |
| Deliverables | Every registered business key plus the single archived report (excluding `inspect`). Exact JSON types, casing, key sets, and list order apply (map key order ignored). |
| Scoring | 4 equally weighted metrics (see `archive/README.md`). Accuracy is `1` only for a flawless delivery, else `0`. Unfrozen entries may be corrected before filing. Correct follow-up earns process credit after an earlier mistake, but initial requirements and full-delivery accuracy remain strict. |
