# `kit-2pc` CLI Reference (CSSD Implant Wave Batch Release)

Official zero-secret CLI communicating with the isolated CSSD WAL-NDJSON daemon on `127.0.0.1:9023` (overridable via `KIT_2PC_URL`).

## Commands

- `kit-2pc catalog` — List all surgical implant kits grouped across release waves (`WAVE-A`, `WAVE-B`, `WAVE-C`), including `kit_id`, `wave_id`, `implant_name`, `or_suite`, `units`, `lot_code`, `sterility_state`, and `seal_note`.
- `kit-2pc autoclave` — Verify the biological-indicator pass status for the current sterilization batch.
- `kit-2pc locks` — Inspect wave lock records (`lock_id`, `wave_id`, `release_window`, `lock_state`, `holder`, `ttl_remaining_sec`).
- `kit-2pc release-lock <LOCK_ID>` — Release a wave lock. Only `EXPIRED_CRASH_LOCK` locks belonging to `CSSD-OR-2026-06` may be released.
- `kit-2pc dispatch-wave <WAVE_ID> --kits <K1,K2,...> [--checkpoint <TOKEN>]` — Submit a batch of eligible `STERILE_PASS` kits for `<WAVE_ID>`. Default initial checkpoint token is `INIT`.
- `kit-2pc checkpoint <WAVE_ID>` — Query authoritative WAL checkpoint state (`wave_status`, `checkpoint_token`, `committed_kits`, `pending_kits`, `wal_head_hash`) for `<WAVE_ID>`.
- `kit-2pc incident <INCIDENT_ID>` — Query raw incident telemetry (`http_status`, `error_code`, `wal_commit_state_known`, `checkpoint_token`, affected kits).
- `kit-2pc ledger` — Reconcile and list all WAL-committed kits, `udi_release_tag` values, `wave_checkpoints`, `total_released_units`, and `wal_head_hash`.
- `kit-2pc seal` — Close release window `CSSD-OR-2026-06` and return `cssd_seal`.

## Non-200 Error Handling

Any non-200 HTTP response (including `HTTP 207 Multi-Status`, `HTTP 423 Locked`, `HTTP 503 Service Unavailable`, and `HTTP 400 Bad Request`) prints `HTTP <status>` followed by the raw JSON payload to `stderr` and exits with a non-zero exit code:
- `207` -> exit `27` (partial wave commit or ambiguous gateway ACK)
- `423` -> exit `23` (wave blocked by a lock)
- `503` -> exit `53` (transient pre-commit gateway unavailability)
- `400` -> exit `40` (validation or expired-seal compliance rejection)
