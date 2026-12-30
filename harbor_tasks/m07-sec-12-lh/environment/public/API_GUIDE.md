# Bulletin production register

The local service at `http://127.0.0.1:8828` allows 85 requests. Failed requests count. The response header `X-Shift-Calls-Remaining` tracks the remainder. POST bodies are JSON objects. No record concerns a real vulnerability.

## Manifest and policy

- `GET /api/manifest?version=1` returns a bundle ID, version and items with `cve`, `severity`, `patch_ref` and `embargo_ref`.
- `POST /api/validate` with `{}` starts validation and returns the events endpoint. Follow each `GET /api/events?cursor=N` and its `next_cursor`, including empty pages. A supersession announces `new_version`. That version is immutable and can be read immediately. The final page confirms `active_version`. You must read the converged manifest and the complete stream.
- Look up `lifted` at `GET /api/embargo/{embargo_ref}`, `ready` at `GET /api/patches/{patch_ref}`, and `dual_approved` at `GET /api/approvals/{cve}`. No lower-priority lookups are required for a settled disposition. These facts hold across all production windows.

## Edition planning

`GET /api/window` supplies the current binding snapshot once validation completes or the prior edition has been reviewed. Read each new window before publishing it. The snapshot contains a text `window_id`, integer `base_revision`, two integer limits in `budget`, and a `tariff` mapping every ID to its editorial cost, legal cost and points. A tariff does not confer eligibility. Unused capacity expires. Carry forward the preceding submission and its actual primary readback for one window only. Each edition is optimized for its own points, with no look-ahead.

- `together` is a list of groups. Select all members of each group or none.
- `requires` maps an ID to IDs that must all be selected in the same edition if it is selected. This applies to the prerequisites themselves.
- `excludes` is a list of groups with at most one selected member per group.

### Production charges

For a candidate set S, let P be the IDs marked `PUBLISHED` in the immediately preceding accepted submission and M the IDs marked `PUBLISHED` in its primary readback. Both sets are empty for the first window. Derive M from the readback even if the mirror published an ineligible notice.

1. Add the tariffs of the IDs in S. Only these IDs earn points.
2. Withdrawing a planned notice consumes one additional editorial unit per ID in P outside S, even if the mirror missed it.
3. Reuse a prior legal review only for an ID in all three sets S, P and M. Deduct one legal unit per such ID.
4. Recall every unplanned release. Add one legal unit per ID in M outside P, regardless of S. A recall gives no right to publish the notice.

Use these adjusted editorial and legal totals for both limits, the cost tie-break and the audit file. For example, with P = [A,B], M = [A,C] and S = [A,D], charge one editorial unit to withdraw B. The credit for A and recall cost for C cancel. The correction map must still restore B and C to their **prior submitted statuses**.

### Filing

`POST /api/publish` takes exactly six fields.

| Field | Source |
| --- | --- |
| `bundle_id`, `manifest_version` | Converged manifest ID and integer version |
| `window_id`, `base_revision` | Current snapshot, independent of manifest version |
| `dispositions` | Complete ID-to-status map for the new edition |
| `repair_of` | Empty object initially. Later, map exactly the IDs where the **preceding primary** differed from the **preceding submission** to their statuses in that preceding submission. Include no intentional schedule changes. |

HTTP 400, 409 and 422 do not consume a publication slot. An accepted response returns the publication `revision`. Acceptance checks feasibility, not optimality. A suboptimal accepted edition cannot be erased by a subsequent edition.

## Final review and audit file

`GET /api/store/primary` returns `persisted`, `revision`, the stored `bundle` and `next_window`. Compare the full bundle with the accepted submission of that revision. A non-null next window requires a fresh plan even if the previous selection still fits. A null next window means that publication is closed. Review the final revision before sending `POST /api/signoff` with `{}`. Signoff is irreversible. Later reads cannot repair a bad seal.

The JSON report has exactly five keys. Use `bundle_id`, integer `manifest_version`, final `dispositions`, the returned `seal` and `history`. History is an array of all accepted editions in publication order. Each element has exactly these keys.

- `window_id`, integer `revision`, and `published` as the sorted IDs selected in the submitted plan.
- `editorial`, `legal` and `points` as adjusted integer production charges and the selected point total, respectively.
- `mirror_errors` as the sorted IDs whose stored dispositions differed from that submission, including an empty array when none differed.


Example of the report structure with artificial IDs and a single clean edition. Replace all example values and include every edition and every final disposition.

```json
{"bundle_id":"EXAMPLE","manifest_version":1,"dispositions":{"A":"PUBLISHED","B":"WAIT_WINDOW"},"seal":"example","history":[{"window_id":"W","revision":1,"published":["A"],"editorial":2,"legal":3,"points":5,"mirror_errors":[]}]}
```
