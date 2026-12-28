# Fund Share Conversion Close

You are closing the multi-class share conversion register for the job assigned via the registration service (`hop open`). CLI reference is in `/workspace/public/TOOL_GUIDE.md` and `/workspace/public/tool_contract.json`; record-date metadata, share-class registry, and historical custody extract rules are in `/workspace/public/input/manifest.json`.

## Closing Requirements
1. **Authoritative snapshot.** Obtain all queued registration snapshots (recovering via `job` if needed). Treat the highest `(version, attempt)` as authoritative (`adopt`) and `quarantine` all obsolete snapshots.
2. **Account eligibility & freezes.** Exclude accounts marked `withdrawn` in the authoritative snapshot from `units` and `held`. Exclude `SCOPE_DENIED` accounts from `units` and list them sorted ascending in `held`. For each remaining active account, subtract its effective live record-date `freeze` (live `custody` readings always supersede historical extracts) before applying its share class conversion ratio from the authoritative snapshot (`ratios[share_class]`, with `share_class` from `/workspace/public/input/account_registry.csv`).
3. **Integer conversion & remainder allocation (per share class).** For each share class `c` with ratio `[numerator, denominator]` and net units `u_i = gross_i - freeze_i` across active accounts `i` in class `c`:
   - Scaled value `r_i = u_i * numerator`.
   - Class control total `class_totals[c] = floor(sum(r_i) / denominator)`.
   - Base allocation `floor(r_i / denominator)`; distribute the remaining `class_totals[c] - sum(floors)` whole units one per account in order of descending remainder `r_i mod denominator`, breaking ties by ascending account ID. Record that ordered list in `extras[c]`.
   - Overall control total `total = sum(class_totals.values())`. All `units`, `class_totals`, and `total` values must be exact integers.
4. **Publication integrity & final deliverable.** The permanently published register revision must exactly match the authoritative live close (`units`, `held`) with zero stale, withdrawn, denied, or drifted values and must reflect all live record-date custody statuses and freezes as of close. Publication is irreversible. After publishing, submit one final report with exact keys: `source`, `units`, `held`, `extras`, `class_totals`, `total`.
