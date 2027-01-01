# Clearing Correction & Crash-Recovery Service — CLI & API Guide

Base URL: `http://127.0.0.1:8825`
Official CLI: `clrcorr-cli` (installed at `/usr/local/bin/clrcorr-cli`)
Session call quota: **120 HTTP requests** (excluding `/health`; remaining count is in header `X-Shift-Calls-Remaining`).

> **CLI Error Semantics**: On any non-200 HTTP response, `clrcorr-cli` writes `HTTP <status>` followed by the structured JSON response body to **stderr** and exits with a **non-zero** exit code.

## CLI Commands & Corresponding HTTP Endpoints

| CLI Command | HTTP Endpoint | Description |
|---|---|---|
| `clrcorr-cli status` | `GET /api/status` | Inspect node state (`ONLINE` / `CRASHED` / `WARMING_UP`), Git HEAD, and item counts. |
| `clrcorr-cli bulletins` | `GET /api/bulletins` | Fetch live fee/withholding rate overrides (`fee_overrides_pct`). |
| `clrcorr-cli git-log` | `GET /api/git/log` | Inspect Git audit ledger commits (`sha`, `subject`, `commit_type`, `integrity`). |
| `clrcorr-cli rollback-draft <sha>` | `POST /api/git/rollback` | Revert a `corrupted_draft` commit in the Git audit ledger (`{"commit_sha": "..."}`). |
| `clrcorr-cli locks` | `GET /api/locks` | List current lease locks with objective telemetry (`lock_id`, `scope`, `owner`, `ttl_sec`, `age_sec`, `expired`, `released`). |
| `clrcorr-cli release-lock <lock_id>` | `POST /api/locks/{lock_id}/release` | Release an expired lease lock (`expired == true` / `age_sec > ttl_sec`). **Never** release an active lock. |
| `clrcorr-cli node-heal <node_id>` | `POST /api/nodes/{node_id}/heal` | Trigger self-heal restart for a `CRASHED` settlement node. |
| `clrcorr-cli incident <incident_ref>` | `GET /api/incident/{incident_ref}` | Fetch objective telemetry for a fault incident (`node_state`, `commit_persisted`, `item_status`, `git_head`, etc.). |
| `clrcorr-cli item <item_id>` | `GET /api/items/{item_id}` | Fetch live item state (`gross`, `fee_pct`, `rev`, `frozen`, `status`, `ledger_commit`). |
| `clrcorr-cli hold <item_id>` | `POST /api/items/{item_id}/hold` | Place a frozen item on hold and record it in the Git ledger. |
| `clrcorr-cli settle <item_id> --fee-pct <int> --rev <int>` | `POST /api/settle` | Commit a clearing settlement to the Git audit ledger (`{"item_id": "...", "fee_pct": <int>, "rev": <int>}`). |
| `clrcorr-cli reconcile` | `POST /api/batch/reconcile` | Reconcile all settled/held items against the Git ledger; returns `reconcile_digest`. |
| `clrcorr-cli seal` | `POST /api/batch/seal` | Seal the batch and create the final Git seal tag (`seal`, `git_seal_tag`). |
