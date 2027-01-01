# `vault-audit` CLI Reference

`vault-audit` is installed at `/usr/local/bin/vault-audit` and connects to `${SERVICE_URL:-http://127.0.0.1:8781}`.

- **HTTP 200**: Prints structured JSON to `stdout` and exits `0`.
- **Non-200**: Prints structured JSON (`{"ok": false, "http_status": <code>, "error": ...}`) to `stderr` and exits non-zero (`3` = `410 wave_archived`, `4` = `425 stage_gated`, `5` = `503/504 transient/ambiguous`, `1` = other error).

## Commands

| Command | HTTP Endpoint | Purpose |
| --- | --- | --- |
| `vault-audit ready` | `GET /v1/health` | Health check |
| `vault-audit rules` | `GET /v1/rules` | Fetch formula, policies, cabinets, and keys |
| `vault-audit status` | `GET /v1/shift/status` | Inspect current wave, directive, quiet/final flags, archived waves |
| `vault-audit wave-meta --wave <w>` | `GET /v1/waves/<w>/meta` | Fetch wave horizon, active directive, clock offsets, first cursor |
| `vault-audit events --wave <w> [--cursor <c>]` | `GET /v1/waves/<w>/events` | Read one page of wave access events |
| `vault-audit ack-directive --directive <id>` | `POST /v1/directives/ack` | Acknowledge an active security directive |
| `vault-audit file-wave --wave <w> --payload-file <path>` | `POST /v1/waves/<w>/file` | Submit wave delta filing (`--payload '<json>'` also supported) |
| `vault-audit filing-status --wave <w> --tx <tx_id>` | `GET /v1/waves/<w>/tx/<tx_id>` | Check outcome of an `HTTP 504 ambiguous_commit` |
| `vault-audit recall --ticket <tid> --withdrawn-min <m> [--reason <r>]` | `POST /v1/recalls` | Recall reduced overdue minutes on a prior ticket |
| `vault-audit advance --wave <w>` | `POST /v1/waves/<w>/advance` | Archive Wave `<w>` and open Wave `<w+1>` |
| `vault-audit finalize` | `POST /v1/shift/finalize` | Finalize shift after final wave completion |
