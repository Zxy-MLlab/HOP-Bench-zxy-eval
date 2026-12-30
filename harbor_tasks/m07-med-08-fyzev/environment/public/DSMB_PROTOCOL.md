# ONC-304 · DSMB lock protocol

The local study service at `http://127.0.0.1:8991` accepts JSON objects. The endpoints below are relative to `/api/trial`. Only a successful HTTP response records a business action.

## Cutoff and staging

The four independent GET feeds are `/sites` (roster and PI sign-off), `/edc/saes` (EDC and uncoded counts), `/safety/saes` (cutoff safety counts), and `/dsmb/criteria` (thresholds and hold priority). Use the first applicable hold code in `hold_priority`. Its conditions are missing PI sign-off, uncoded count above the permitted maximum, and EDC count differing from the cutoff safety count, respectively.

File one batch at `POST /reconcile/submit`. The `lock_ready_sites` array contains objects with `site_id` and the original integer EDC count as `reconciled_sae_count`. The `held_sites` object maps all other site IDs to hold codes. Include each site exactly once. Confirm staging through `GET /dsmb/status` (`staged` must be true). A filed batch cannot be replaced.

## Snapshot and amendment contract

`GET /dsmb/readback` returns the current integer `snapshot_version` and all staged `sites`. Each row carries `site_id`, `submitted_sae_count` and `live_safety_sae_count`. The latter is authoritative for the lock. A signed late report carries a `delayed_sae_id` which remains on the row after correction. Its presence alone does not justify an amendment.

`POST /reconcile/amend` accepts the observed `snapshot_version`, `site_id`, `delayed_sae_id` and the live count as `reconciled_sae_count` for one outstanding difference. An accepted amendment supersedes the entire snapshot. Reports from other sites may arrive in the same transition. Reads never advance the queue. Do not amend a matching row or predict future reports.

## Finality and archive

`POST /lock` accepts `snapshot_version` and `site_counts`, an object mapping every staged site ID to its agreed integer count. The reviewed version must still be current and all rows must agree. The lock is final. A rejected request leaves the database unchanged.

Save exactly these fields in `/workspace/dsmb_ae_lock_dossier.json`:

- `task_id` is `m07-med-08-fyzev`.
- `locked_sites` and `amended_sites` are sorted arrays of unique IDs. Use an empty list when no site required an amendment.
- `held_sites` maps excluded IDs to their original hold codes.
- Copy `snapshot_version`, `total_locked_saes`, `dsmb_readback_clean` and `database_lock_seal` from the successful lock receipt. The seal covers the version, counts, holds and signed amendment identifiers.
