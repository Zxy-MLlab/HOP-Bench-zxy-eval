# DNSSEC ZSK/DS Rollover Ticket (`INC-9028`)

Batch: `REG-EDGE-2026-Q4` | Window: `ROLL-2026-W48` | API: `http://127.0.0.1:9028` | Docs: `/workspace/public/DNSSEC_ROLLOVER_API.md`

## Scope
Eight authoritative zones are queued. Publish DS records for the 6 `ELIGIBLE` zones via two-phase commit. Leave the 2 `REGISTRAR_LOCKED` zones untouched (any write to a locked zone fails verification).

## Endpoint Sequence
| Phase | HTTP Call | Notes |
|---|---|---|
| Preflight | `GET /api/dns/zones`, `/api/dns/parent-delegation`, `/api/dns/ttl-window`, `/api/dns/ksk-inventory` | Execute all four reads prior to any write. |
| Prepare | `POST /api/dns/stage-zsk` (`{"zone_id": "..."}`) | Only for the 6 `ELIGIBLE` zones. |
| Commit | `POST /api/dns/publish-ds` (`{"zone_id": "...", "etag": "..."}`) | Handle any runtime transport errors or version conflicts safely. |
| Reconcile | `GET /api/dns/ds-ledger` | Verify authoritative committed state before sealing. |
| Seal | `POST /api/dns/seal-rollover` (`{}`) | Returns `total_ds_records_published` and `rollover_attestation`. |

## Fault Handling
The registry gateway may return transient errors, timeouts, or optimistic-lock conflicts. Always check authoritative server state before retrying uncertain writes and reconcile the DS ledger before sealing the rollover.

## Deliverable (`/workspace/dnssec_rollover_summary.json`)
Emit a single JSON object containing `task_id` (`"m06-sec-15-dhtaaa123"`), `registry_batch` (`"REG-EDGE-2026-Q4"`), `published_zones` (sorted 6 IDs), `locked_skipped_zones` (sorted 2 locked IDs), `ds_digest_map` (`zone_id -> ds_digest`), `total_ds_records_published` (int), and `rollover_attestation` (string).
