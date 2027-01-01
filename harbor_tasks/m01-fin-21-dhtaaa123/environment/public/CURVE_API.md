# Treasury Yield-Curve Alert Register — CLI & HTTP Reference

Service URL: `http://127.0.0.1:8798` | Official CLI: `yc-reg` (`/usr/local/bin/yc-reg`) | Hard Quota: **80 calls** (`X-YC-Calls-Remaining`).

## CLI Exit-Code Contract (`yc-reg`)
- HTTP `200`: prints JSON response to **stdout**, exits `0`.
- Any non-`200` HTTP response (`202`, `400`, `404`, `409`, `410`, `425`, `429`, `503`): prints structured JSON error `{"http_status", "error", "body"}` to **stderr** and exits **non-zero** (`2` for `202`, `3` for `425`, `4` for `4xx`, `5` for `503`, `6` for `410`).

## Commands & Endpoints

| CLI Command | HTTP Endpoint | Description |
| --- | --- | --- |
| `yc-reg status` | `GET /v1/status` | Current stage, settled stages, active alert threshold, close readiness, quota remaining |
| `yc-reg audit-log` | `GET /v1/audit/log` | Git audit repository commit log (`commit`, `message`) |
| `yc-reg opening --page <N>` | `GET /v1/feed/opening?page=<N>` | Stage 1 paginated dealer quotes (`has_more`, `next_page`, `quotes`). Archived (`410`) after Stage 1 commits |
| `yc-reg feed --stage <2..6>` | `GET /v1/feed/stage/<K>` | Stage K revisions, `flagged_quotes`, `retractions`, and optional `policy_update`. Returns `425` if gated; `410` after settled (No-Replay) |
| `yc-reg revalidate <quote_id>` | `POST /v1/quotes/<id>/revalidate` | Revalidate flagged quote (`503` on `POISON_FEED`; `202 PENDING_ACK` -> `200 CONFIRMED` on `SLOW_ACK`) |
| `yc-reg quarantine <quote_id>` | `POST /v1/quotes/<id>/quarantine` | Quarantine a `POISON_FEED` quote after exact SLA `503` count (`TIER1: 4`, `TIER2: 3`, `TIER3: 2`) |
| `yc-reg tx-status --stage <K>` | `GET /v1/register/tx_status?stage=<K>` | Query commit outcome after `202 AMBIGUOUS_COMMIT` (`committed`, `git_commit`) |
| `yc-reg commit --stage <K> --payload '<json>'` | `POST /v1/register/stage/<K>` | Commit stage K snapshot to Git audit repo. Payload: `{"medians_bp": {...}, "alert_spreads": [...], "threshold_bp": <int>}`. Returns `409` on duplicate settled stage (No-Replay) |
| `yc-reg close-check` | `POST /v1/register/close_check` | Finality poll after Stage 6 (`202 close_ready=false` x2, `200 close_ready=true` on 3rd call) |
| `yc-reg seal --payload '<json>'` | `POST /v1/register/seal` | Final immutable seal into Git audit repo + tag (`SEALED`) |
