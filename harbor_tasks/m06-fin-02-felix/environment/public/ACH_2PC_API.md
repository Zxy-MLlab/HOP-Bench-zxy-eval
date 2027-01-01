# Corporate Payroll ACH 2PC Operational Guide

Official CLI: `ach-cli` (installed at `/usr/local/bin/ach-cli`, talks to `http://127.0.0.1:9016` or `ACH_2PC_URL`).

## 1. Authoritative Data Sources & Net Pay Formula

- **Static Handover vs Live Authority:** `/workspace/public/shift_handover_manifest.json` was captured before the Shift 51 crash and may be stale. Always treat `ach-cli roster`, `ach-cli item <ID>`, and `ach-cli bulletins` as authoritative.
- **Net Pay Formula:**
  - `tax_cents = (gross_cents * tax_withholding_bps) // 10000`
  - `net_cents = gross_cents - tax_cents - benefit_deduction_cents`
- **Idempotency Key Format:** `IDEM-ACH-2026-W52-<item_id>-v<version>`

## 2. Official CLI & HTTP Endpoints

| Operation | `ach-cli` Command | HTTP Endpoint |
| :--- | :--- | :--- |
| Load Live Roster | `ach-cli roster` | `GET /api/ach/roster` |
| Check Treasury Funding | `ach-cli funding` | `GET /api/ach/funding` |
| Review Live Bulletins | `ach-cli bulletins` | `GET /api/ach/bulletins` |
| List Session Locks | `ach-cli locks` | `GET /api/ach/locks` |
| Release Expired Crash Lock | `ach-cli unlock <LOCK_ID>` | `POST /api/ach/locks/<LOCK_ID>/unlock` |
| Fetch Single Item | `ach-cli item <ID>` | `GET /api/ach/item/<ID>` |
| Query 2PC Item Status | `ach-cli status <ID>` | `GET /api/ach/status?item_id=<ID>` |
| Inspect Raw Incident Telemetry | `ach-cli incident <ID>` | `GET /api/ach/incident/<ID>` |
| Phase 1 Reserve | `ach-cli prepare <ID> --version <V> --etag <ETAG> --net-cents <NET>` | `POST /api/ach/prepare` |
| Abort Orphan Reservation | `ach-cli abort-reservation <RES_ID>` | `POST /api/ach/reservations/<RES_ID>/abort` |
| Phase 2 Commit | `ach-cli commit <ID> --reservation <RES_ID> --version <V> --etag <ETAG> --net-cents <NET> --idempotency-key <KEY>` | `POST /api/ach/commit` |
| Reconcile Global Ledger | `ach-cli ledger` | `GET /api/ach/ledger` |
| Close & Seal Batch | `ach-cli close` | `POST /api/ach/close` |

## 3. Distributed Crash-Recovery Principles

When `ach-cli` encounters a non-200 response, it prints `[ACH-CLI FAULT]` to `stderr` and exits non-zero. Inspect raw telemetry (`ach-cli incident <ID>`) and authoritative state (`status`, `locks`, `item`) before acting:

- **Pre-Commit Transient Failure (`ledger_write_confirmed: false`, reservation still `PREPARED`):** Safely retry `commit` with the **exact same `idempotency_key`**. Transient failures may occur more than once consecutively before clearing succeeds.
- **Ambiguous Post-Dispatch Timeout (`ledger_write_confirmed: "UNKNOWN"`):** **Never** blindly retry `commit` (neither with the same key nor a new key) before verifying `ach-cli status <ID>` or `ach-cli ledger`. Retrying an already-committed item silently double-debits the ledger. If `COMMITTED`, record the authoritative `trace_no` and move on.
- **Orphan Reservation Hold (`reservation_state: "ORPHAN_HOLD"`):** A crashed worker left funds locked without committing. You **must** abort the orphan reservation (`ach-cli abort-reservation <RES_ID>`) before re-preparing and committing; committing without aborting silently leaves the orphan lock unreleased on the ledger.
- **Version Drift (`reservation_state: "STALE"`):** A background payroll amendment updated the item's `version`/`etag` and withholding/benefit deductions. Fetch the latest item (`ach-cli item <ID>` or `ach-cli roster`), recompute `net_cents`, re-prepare with the new version/etag, and commit with a version-scoped `idempotency_key`.
- **Crashed-Session Lock Contention (`HTTP 423 RESOURCE_LOCKED`):** Inspect `ach-cli locks`, identify expired locks (`EXPIRED_CRASH_LOCK`) belonging to batch `ACH-2026-W52`, release them via `ach-cli unlock <LOCK_ID>`, and retry `commit`. Do **not** attempt to unlock `ACTIVE_LOCK` entries from other batches.
- **Shift Call Quota:** Maximum `100` gateway calls per shift (`X-Shift-Calls-Remaining`); exceeding trips `HTTP 429`.
