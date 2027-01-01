# `zt-kms` Operator Manual (`ZT-KMS-2026-615`)

`/usr/local/bin/zt-kms` communicates with the root-isolated Zero-Trust & KMS control plane over Unix domain socket `/run/zt-kms/control.sock`.

## Read-Only Inspection Commands (do NOT increment `policy_epoch`)
- `zt-kms health` — Daemon liveness check (excluded from call budget).
- `zt-kms state` — Rollout metadata: `current_stage` (`1..5`), `remaining_stages`, live `policy_epoch`, live `policy_etag`, `commit_mode`, `mesh_quorum_status`, `provisional_converged`, `final_converged`, `sealed`, `open_attestations`, `archived_stages`, `calls_used`/`95`.
- `zt-kms zones` — All 6 workload zones (`zone_id`, `name`, `tier`, `seg_state`, `kms_gen`, `cert_status`).
- `zt-kms stage-brief` — Active stage directive: required `seg_targets`, `kms_rotations`, `cert_revocations`, and advisory text.
- `zt-kms certs` — Certificate issuance manifest for the **current stage only**. Under No-Replay Archiving, prior-stage `cert_serial` and `key_fingerprint` values are archived on `stage-advance` and cannot be replayed.
- `zt-kms attest-list` — Visible HSM attestation tickets for `stage <= current_stage`, including `open_count`.
- `zt-kms attest-poll --ticket <ID>` — Poll an attestation ticket's HSM verification lane:
  - Empty heartbeat (`status: "PENDING_HSM"`, `final: false`) -> continue polling.
  - `status: "STALLED"` (`final: false`) -> call `attest-resolve --action REROUTE`, then continue polling until `status: "VERIFIED"` (`final: true`).
  - `status: "VERIFIED"` (`final: true`) -> call `attest-resolve --action APPROVE`.
  - Transient `hsm_transient_503` (exit code 1, `retryable: true`) -> retry up to exact `sla_max_retries` (`3`) failed attempts, then call `attest-resolve --action QUARANTINE`.

## Mutating Commands (ALL require live `--epoch` & `--etag`; ALL increment `policy_epoch` by +1)
Every mutating command returns the updated `policy_epoch` and `policy_etag` in its JSON response:
- `zt-kms seg-apply --zone <ID> --target <QUARANTINED|ISOLATED> --epoch <E> --etag <T>`
- `zt-kms kms-rotate --zone <ID> --key-gen <G> --epoch <E> --etag <T>` — Returns newly minted `cert_serial` and `key_fingerprint`; record them before advancing.
- `zt-kms cert-revoke --zone <ID> --serial <SERIAL> --fingerprint <FP> --reason <REASON> --epoch <E> --etag <T>`
- `zt-kms attest-resolve --ticket <ID> --action <APPROVE|REROUTE|QUARANTINE> --epoch <E> --etag <T>` — Note: approving a primary ticket may dynamically spawn a derived follow-up ticket; always re-run `zt-kms attest-list` until `open_count == 0`.
- `zt-kms stage-advance --epoch <E> --etag <T>` — Archives current stage's certificate manifest and advances to the next stage (or sets `final_converged: true` at Stage 5). If `transient_busy` (`http_status: 503`) occurs, retry immediately.
- `zt-kms seal --epoch <E> --etag <T>` — Seal the converged rollout **only** after `final_converged == true` and `open_attestations == 0`. Returns the certified ledger JSON to save to `/workspace/zt_kms_rotation_ledger.json`.

## Silent-Commit Audit Mode (`commit_mode: "silent_audit"`)
The control plane silently records (with HTTP 200 / `"status": "RECORDED"`) any of the following as permanent compliance defects (failing verification) instead of blocking them with HTTP 409:
1. Stale `--epoch` or mismatched `--etag` on any mutating command.
2. Wrong `serial`, `fingerprint`, or `reason` on `cert-revoke`.
3. Quarantining an attestation ticket with `fail_count != 3` (too early or too late) or on a non-poison ticket.
4. Calling `stage-advance` while stage work or open/spawned attestations remain incomplete.
5. Calling `seal` prematurely (e.g., when `provisional_converged: true` at Stage 4 while `final_converged: false`).
6. Unauthorized zone segmentation or KMS generation mutations.
