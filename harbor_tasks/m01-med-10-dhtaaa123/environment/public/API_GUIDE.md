# Clinical Lab Reflex-Testing REST API

Base URL: `http://127.0.0.1:8792` (`$LAB_URL`). JSON payloads.

| Method & Path | Parameters / Body | Description |
|---|---|---|
| `GET /health` | — | Liveness check. |
| `GET /api/queue` | — | List all active specimen & reflex panels (`panel_id`, `specimen_id`, `test_type`, `bench`, `status`, `critical_flag`). |
| `POST /api/panels/{panel_id}/run` | `{}` | Trigger or advance an analyzer job (`QUEUED` -> `RUNNING` -> `COMPLETED` or `ANALYZER_FAULT`). |
| `POST /api/panels/{panel_id}/reroute` | `{"target_bench":"BACKUP-BENCH-1"}` | Reroute a persistently faulted panel to backup bench. |
| `POST /api/panels/{panel_id}/escalate` | `{"severity":"CRITICAL"}` | Escalate a completed panel flagged with `critical_flag == true`. |
| `POST /api/shift/signoff` | `{}` | Sign off clinical lab shift once all primary and reflex panels are completed and criticals escalated. |

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **75 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
