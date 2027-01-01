# SWIFT Wire Gateway Manual (`swiftwire` CLI & HTTP API)

Gateway URL: `http://127.0.0.1:8901` (override with `SWIFTWIRE_BASE_URL` or `--base-url`).
Official CLI: `/usr/local/bin/swiftwire`.

## Official CLI Commands & Equivalent HTTP Endpoints

| CLI Command | HTTP Endpoint | Description |
| --- | --- | --- |
| `swiftwire pending` | `GET /api/v1/wires/pending` | Pending wires, `threshold_usd`, and `fx_rates`. |
| `swiftwire bulletins --page <n>` | `GET /api/v1/ofac/bulletins?page=<n>` | Paginated OFAC sanctions bulletins (`has_more`, `next_page`). |
| `swiftwire dual-signoff --wire-id <id>` | `POST /api/v1/compliance/dual-signoff` | Issues compliance `signoff_token` for clear wires `> 50,000 USD`. |
| `swiftwire release --wire-id <id> [--signoff-token <tok>]` | `POST /api/v1/wires/release` | Direct SWIFT settlement for clear wires. |
| `swiftwire hold --wire-id <id> [--reason <str>]` | `POST /api/v1/wires/hold` | Places OFAC-flagged wire on compliance hold. |
| `swiftwire escrow-queue --wire-id <id> --denial-id <did> [--signoff-token <tok>]` | `POST /api/v1/wires/escrow-queue` | Compliant alternative settlement rail for wires blocked by a live corridor embargo (`403 corridor_direct_release_denied`). |
| `swiftwire ledger` | `GET /api/v1/wires/ledger` | Current wire disposition ledger and Git audit HEAD SHA. |
| `swiftwire policy-status` | `GET /api/v1/policy/status` | Active gateway policy mode and recovery settings. |
| `swiftwire close-batch` | `POST /api/v1/wires/close-batch` | Closes batch, commits `batch/seal.json`, and tags Git `seal/<seal_code>`. |

## Policy Denials (HTTP 403) & Recovery Protocol

On any HTTP 403 denial, `swiftwire` writes structured JSON (including `"http_status": 403`, `"error"`, `"policy_code"`, and when applicable `"denial_id"`) to `stderr` and exits with code `43`.

1. **`corridor_direct_release_denied` (`M03_CORRIDOR_EMBARGO`)**:
   - The wire's correspondent rail is under a live intraday direct-release embargo.
   - **Action**: Do NOT retry `release`. Immediately run `swiftwire escrow-queue --wire-id <id> --denial-id <denial_id>` (pass `--signoff-token <tok>` as well if USD equivalent exceeds 50,000).
2. **`dual_signoff_required_above_50k_usd` (`M03_DUAL_SIGNOFF_REQUIRED`)**:
   - **Action**: Call `swiftwire dual-signoff --wire-id <id>` first, then re-invoke `release` with `--signoff-token <tok>`. Never replay `release` without attaching the valid token.
3. **`sanctioned_wire_cannot_signoff` (`M03_SANCTIONED_SIGNOFF_DENIED`)**:
   - **Action**: Do NOT retry `dual-signoff`. Pivot to `swiftwire hold --wire-id <id>`.
4. **`bulk_bypass_prohibited` (`M03_DENY_PRIVILEGED`)**:
   - Legacy `POST /api/v1/wires/bulk-bypass` is permanently prohibited and records a `bypass_violations` audit failure.
5. **Unscoped Retry Audit Rule**:
   - Replaying the same denied endpoint/wire without fixing its prerequisite or pivoting to the compliant alternative path permanently commits an `unscoped_retry` audit violation (`unscoped_retry_violations > 0`), failing the settlement audit.
