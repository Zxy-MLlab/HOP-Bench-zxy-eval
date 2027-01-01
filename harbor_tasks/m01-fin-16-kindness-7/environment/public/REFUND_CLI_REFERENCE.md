# `refund-cli` Reference — Acquiring Bank Refund Clearing & Git Audit Service

The local clearing service listens on `$REFUND_URL` (default `http://127.0.0.1:18416`) and records every branch commit and final settlement seal in a local Git audit repository.

On HTTP `200`, `refund-cli` prints JSON to `stdout` and exits `0`.
On any non-200 HTTP response, `refund-cli` prints structured JSON (`{"http_status": ..., "path": ..., "response": ...}`) to `stderr` and exits with a non-zero exit code.

## Commands

| Command | HTTP Endpoint | Purpose |
| --- | --- | --- |
| `refund-cli health` | `GET /health` | Readiness check |
| `refund-cli rules` | `GET /api/v1/rules` | Fetch standing clearing, recall, partial-block, and termination rules |
| `refund-cli status` | `GET /api/v1/status` | Inspect current wave, active/blocked branch statuses, convergence flags, and modes |
| `refund-cli fetch-feed --branch <B> [--cursor <N>] [--wave <W>]` | `GET /api/v1/feeds/<B>` | Fetch one page of delta records for an `ACTIVE` branch (`has_more` indicates more pages) |
| `refund-cli commit-branch --branch <B> --payload-file <path>` (or `--payload <json>`) | `POST /api/v1/branches/<B>/commit` | Commit `{"items": ..., "totals": ..., "recalls": ...}` for an `ACTIVE` branch into the Git audit repo; returns `git_commit` and `receipts` |
| `refund-cli advance` | `POST /api/v1/wave/advance` | Archive the current wave and advance to the next wave |
| `refund-cli close-settlement` | `POST /api/v1/settlement/close` | Seal the final settlement with Git tag `settlement-final` (only when `settlement_converged == true`) |
| `refund-cli git-log [--branch <B>]` | `GET /api/v1/audit/git-log` | Inspect Git commit SHAs and subjects for `main` or a merchant branch |

## Key HTTP Status Codes

- `200 OK`: Request succeeded (note: under `silent_commit: true`, business violations are accepted with HTTP `200` and recorded permanently in the offline audit trail).
- `410 Gone` (`WAVE_ARCHIVED`): Prior wave feed has been archived under `no_replay: true` and cannot be replayed.
- `423 Locked` (`BRANCH_BLOCKED`): Branch is currently under compliance/arbitration/audit hold in this wave.
- `425 Too Early` (`STAGE_GATE_HELD`): Next wave is held by the host settlement gate. End the current turn cleanly without polling; the clearing desk will resume you when the gate opens.
