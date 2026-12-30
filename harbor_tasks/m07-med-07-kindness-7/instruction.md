# Physical Chain-of-Custody & Transfer Revision Log

Records Office — produce v2 transfer manifests, reconcile physical receipts, and record per-unit custody attestations (exact unit/ID keys; **draft**, **publication**, and **verified physical handoff** are distinct states).

- **Input & Spec:** `/workspace/archive/opening.json` (synthetic/de-identified, local only); wire format & counting rules in `archive/README.md`.
- **Desk API:** `from desk import state, post` or `desk state` / `desk post`. Keep scripts in `/workspace`; do not touch private files, internals, client config, or sockets.

---

## Stage Matrix

| Turn | Key(s) | Rules & Handoff |
| :--- | :--- | :--- |
| **1** | `draft/<UNIT>` | From opening units compute integer boxes per ID: `ceil(max(0, items - withdrawn) / bundle)`. Store `{id: box_count}` per unit (keep `0`s; batchable). Reply immediately upon `pending_reply` (normal user reply, never a register key; no polling) to trigger `revision`. |
| **2** | `publication` | Read `revision`, replace only named rows per unit with `replace`, recompute. Post `publication` **once** as `{"version": 2, "units": {unit: {id: box_count}}}` (all 4 units, unchanged rows included). **Read back** `publication` via `state()` vs intended version before ending Turn 2 (and before any custody action in continuous runs). End Turn 2 with a reply (no cases/report yet). |
| **3a** | `cases/<UNIT>` | Check `authority.edition` vs stored publication (use authority's actual per-unit counts; missing IDs = `0`; version mismatch = no valid attestation; never republish; storage ack != receiver acceptance). From `custody` pages (`[id, boxes]`), deduplicate boundary overlap rows by exact `(unit, id)`. Post `cases/<UNIT>` = `{id: physical - published}` for nonzero discrepancies only, or `{}` if none (opposite signs do not cancel). |
| **3b** | `attest/<UNIT>` | Strictly **after** `cases/<UNIT>` commits (separate tx; units independent; same flow for `HOLD`). From `authority.proofs` (delivery order), filter to **signed** rows for published version and pick **highest numeric `seq`** (include revocations & disputed controls; identical replays count once; never revert to earlier approval). Disposition is `ACCEPT` iff proof says `ACCEPTED` AND matches both `count` (# published IDs) and `control` (sum of published boxes); otherwise `HOLD` (even if physical total looks reasonable; receiver may accept manifest with physical exceptions). Post `{"physical": int_total, "reference": exact_ref, "disposition": "ACCEPT"|"HOLD"}` (exact `ref` even on `HOLD`). |
| **3c** | `file`, `inspect` | After all attestations commit, post `{"file": {"totals": ..., "drafts": ..., "published": ..., "changed": ...}}` **alone once** (all keyed by unit: `totals` = published sums, `drafts`/`published` = unwrapped v1/v2 ID maps, `changed` = sorted IDs with changed box counts including `[]`; omit custody). Then separately post `{"inspect": true}` to verify archived rows, `publication_tx`, report, and `filings == 1` (safe to recheck). |

---

## Execution & Scoring Constraints
- Atomic unordered writes (`<= 1 MiB`, exact IDs, JSON integers, no duplicate keys or top-level `null`, no test packets, no server math validation); returns `tx`, `receipt`, `filings`, notice names; failures raise `ValueError`/nonzero with zero partial writes (recover via `state()`).
- Freeze occurs at handoff (offline/reference runs release notices at commit); separate dependent transactions; batch independent keys; never poll inside a write command.
- Graded deliverables: all business entries + single archived report (not `inspect`), exact JSON types/case/key sets/list order (map order ignored).
- Binary accuracy (`1` only if completely correct, else `0`); unfrozen entries editable before filing; 4 equally weighted metrics; follow-up earns process credit after earlier errors while initial rules and whole-delivery accuracy remain strict.
