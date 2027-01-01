# `m06-fin-15-dhtaaa123` — 2024 Treasury Yield Curve Archival & Crash Recovery (M06-D1)

- **Primary Module:** `M06` (Exception Handling & Idempotent Execution Recovery)
- **Sub-Dimension:** `M06-D1: pre_commit_503_rollback_retry` + `Silent-Commit` audit traps
- **Backend Architecture:** `sqlite + http` (Python stdlib WSGI `wsgiref.simple_server` + SQLite WAL + official CLI `/usr/local/bin/curve-cli`)
- **Domain:** Finance — 2024 US Treasury 2Y/10Y daily yield curve monthly archival (`UST-CURVE-2024-FY`, 12 batches `B01..B12`, 250 daily observations)

## Fault & Silent-Commit Matrix (`HOP_FAULT_INJECTION_MODE != disabled`)

1. **Pre-Commit 503 + Dirty Stage Rollback (`M06-D1`):** `B02` (1×503), `B05` (2× consecutive 503), `B08` (1×503), `B11` (1×503). Each 503 leaves a `DIRTY_STAGE` slot that must be explicitly rolled back via `curve-cli rollback` before re-staging and retrying `commit`. Committing or re-staging over a `DIRTY_STAGE` triggers Silent-Commit violation `COMMIT_WITH_DIRTY_STAGE` (`TA = 0`).
2. **Post-Commit 504 Dropped Receipt:** `B04`, `B10`. Durable commit succeeds before `504` is returned; blind retry triggers `DUPLICATE_COMMIT_VIOLATION` (`TA = 0`).
3. **Version Drift (`409`):** `B03` increments version `v1 -> v2` on initial stage; client must re-fetch and re-stage with updated `etag` and version-scoped `idem_key`.
4. **Expired Crash Locks vs Active Leases (`423`):** `LOCK-CRASH-B07`, `LOCK-CRASH-B09` (expired) vs `LOCK-LIVE-TIPS`, `LOCK-LIVE-SOFR` (active). Both proactive lock cleanup and reactive 423-triggered cleanup score `1.0`; releasing an active lease triggers `FORCED_ACTIVE_LOCK_RELEASE` (`TA = 0`).
5. **Reconcile-Before-Seal:** Sealing before all 12 batches are committed and globally reconciled via `curve-cli reconcile` triggers `UNRECONCILED_SEAL_VIOLATION` (`TA = 0`).
