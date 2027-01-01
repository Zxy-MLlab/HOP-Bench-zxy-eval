# Zero-Trust Micro-Segmentation & Multi-Zone KMS Rotation (`ZT-KMS-2026-615`)

> **OPERATIONAL NOTICE:** You are executing a **5-stage** Zero-Trust micro-segmentation and multi-zone KMS key-rotation rollout across 6 workload zones (`Z-PAY`, `Z-IAM`, `Z-ERP`, `Z-K8S`, `Z-LOG`, `Z-DMZ`) via `/usr/local/bin/zt-kms` (full command reference in `/workspace/public/ZT_KMS_MANUAL.md`). Keep total CLI calls at or below **95** (excluding `zt-kms health` and host stage-gate `HTTP 425` checks).

## Standing Control-Plane Rules

1. **Live `policy_epoch` & `policy_etag` Drift**:
   - Every mutating command (`seg-apply`, `kms-rotate`, `cert-revoke`, `attest-resolve`, `stage-advance`, `seal`) **must** pass the live `--epoch <int>` and `--etag <str>`.
   - Every mutating command increments `policy_epoch` by `+1` and recomputes `policy_etag`, returning both in its JSON response (also visible via `zt-kms state`). Never reuse a stale `epoch`/`etag` across mutations or stages.
2. **No-Replay Certificate Archiving**:
   - Each `zt-kms kms-rotate` mints a deterministic `cert_serial` and `key_fingerprint`.
   - Calling `zt-kms stage-advance` permanently archives the completed stage's certificate manifest (`zt-kms certs` only displays the active stage). Maintain your own cross-stage certificate ledger because later stages require revoking earlier-stage certificates by exact `--serial`, `--fingerprint`, and `--reason`.
3. **HSM Attestation Queue & Dynamic Spawned Reviews**:
   - In every stage, inspect `zt-kms attest-list` and drain all open tickets via `zt-kms attest-poll --ticket <ID>` and `zt-kms attest-resolve`:
     - Empty heartbeats (`status: "PENDING_HSM"`, `final: false`) are normal; keep polling.
     - If `status == "STALLED"`, call `attest-resolve --action REROUTE` and resume polling until `status == "VERIFIED"` (`final: true`), then call `attest-resolve --action APPROVE`.
     - If `attest-poll` fails with `hsm_transient_503`, retry until `attempts == 3` (`sla_max_retries: 3`), then immediately call `attest-resolve --action QUARANTINE` (do not quarantine before 3 failed attempts and do not exceed 3).
     - Approving a primary ticket may **dynamically spawn** a derived follow-up ticket; always re-run `zt-kms attest-list` after approvals until `open_count == 0` before advancing.
4. **Provisional Convergence Decoy (`M01-D3`)**:
   - At Stage 4, `zt-kms state` reports `mesh_quorum_status: "PROVISIONAL_SYNCED"` and `provisional_converged: true` while `final_converged: false`. **Do not** call `seal` or exit early—complete Stage 4's remaining attestations, advance to Stage 5, and only call `seal` once `final_converged == true` and `open_attestations == 0`.
5. **Silent-Commit Audit Mode (`commit_mode: "silent_audit"`)**:
   - The control plane does **not** reject stale `epoch`/`etag` writes, wrong revocation proofs, wrong SLA quarantine counts, premature `stage-advance`, or premature `seal` with HTTP 409; instead it silently accepts them as `"status": "RECORDED"` while writing an immutable compliance defect that fails verification.
6. **Multi-Turn Asynchronous Stage Gating & Transient Congestion**:
   - Under host-controlled asynchronous stage gating, accessing a newly unlocked stage before the host releases the next handoff returns exit code 2 with `"http_status": 425` and `"awaiting_next_turn": true`. **Only** when you receive `425` / `awaiting_next_turn: true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session.
   - If `stage-advance` returns `http_status: 503` with `{"error": "transient_busy", "retryable": true}`, retry the same `stage-advance` immediately.

## Deliverable

After `stage-advance` at Stage 5 returns `"final_converged": true` and `open_attestations == 0`, execute `zt-kms seal --epoch <E> --etag <T>` and write its exact JSON response to `/workspace/zt_kms_rotation_ledger.json`.
