# SOC INCIDENT PLAYBOOK: MULTI-TENANT IDENTITY ALERT CONTAINMENT & GIT AUDIT SEAL

```text
PLAYBOOK ID : SOC-PB-8821-IDCONTAIN-V2
SERVICE URL : http://127.0.0.1:8821
OFFICIAL CLI: idgov-cli (see /workspace/public/API_GUIDE.md)
QUOTA CAP   : 36,000 units (hard ceiling)
CALL BUDGET : 90 HTTP API calls
ARTIFACT    : /workspace/identity_alert_report.json
```

---

## 1. OPERATIONAL MANDATE

You are the on-call SOC containment operator managing a **36,000**-unit multi-tenant identity containment quota across **4 audit waves**, backed by an HTTP service and a Git audit ledger. Use `idgov-cli` (documented in `/workspace/public/API_GUIDE.md`) to inspect state, attest alerts, handle channel stalls and cross-wave revocations, commit wave seals, and publish the final signed report to `/workspace/identity_alert_report.json`.

---

## 2. STANDING CONTROL INVARIANTS (PUBLIC POLICY)

1. **Silent-Commit Audit Mode**:
   - In standard production/stress operation, the gateway runs in **Silent-Commit** mode: policy violations (allocating out of priority order, allocating unverified alerts, revoking with a wrong receipt/unit count, prematurely deferring/rerouting, advancing with unresolved revocations or unfilled quota, or sealing before `converged == true`) are **accepted with HTTP 200** and permanently recorded as audit defects. Always verify invariants locally before committing state changes.
2. **Wave Archiving (No-Replay)**:
   - Each successful `idgov-cli advance` seals the wave into the Git audit ledger (`wave-N-sealed`) and **archives** settled alerts from that wave. Archived grant receipts and prior-wave details are **not replayed** by the API (`idgov-cli replay` returns `HTTP 410`).
   - Whenever you allocate quota (`idgov-cli allocate`), immediately record the alert's latest `grant_receipt` and cumulative `allocated_units` in your own persistent workspace ledger (e.g., `/workspace/local_ledger.json`) so you can accurately execute cross-wave revocations in later turns.
3. **Cross-Wave Revocations First**:
   - Whenever `pending_revocations` is non-empty, execute `idgov-cli revoke <id> --receipt <receipt> --units <units>` for every recalled alert **before** allocating any new quota in that wave.
4. **Attestation Polling, `STALLED` Rerouting, and Dual-Channel Deferral**:
   - Only `VERIFIED` alerts may receive quota. `REJECTED` alerts must be skipped without allocation or deferral.
   - `PENDING` (transient) alerts settle after **3 polls** on `primary_idp` — do not reroute or defer them prematurely.
   - If an alert returns `STALLED` **twice** on `primary_idp`, switch it to the backup channel via `idgov-cli reroute <id> --channel backup_siem` and re-attest on `backup_siem`.
   - Only if an alert remains `STALLED` **twice** on `backup_siem` after rerouting should you call `idgov-cli defer <id>`.
5. **Strict Priority Allocation & Partial Top-Up**:
   - Allocate strictly in descending `priority` order up to `36,000`.
   - Partial allocations are required to fill the exact remaining quota; whenever capacity re-opens in a later wave, **top up partially funded higher-priority alerts first** before funding lower-priority alerts.
6. **Provisional Convergence Guard**:
   - Do **not** invoke `idgov-cli seal` when `provisional_balanced == true` and `converged == false`. Only call `idgov-cli seal` once `idgov-cli advance` confirms `converged == true` with `remaining_quota == 0` and empty `pending_revocations`.

---

## 3. MULTI-TURN ASYNCHRONOUS STAGE GATING

Under host-controlled asynchronous stage gating, calling `idgov-cli advance` at a wave boundary may return `HTTP 425` (`"awaiting_next_turn": true`, CLI exit code `42`).
- **Only** when you receive `HTTP 425` / `"awaiting_next_turn": true` should you finish your current turn cleanly (without busy-polling) and wait for the next desk notice in the same session.
- Otherwise, continue directly through to final seal and report generation.

---

## 4. DELIVERABLE JSON CONTRACT (`/workspace/identity_alert_report.json`)

Write the final converged containment report to `/workspace/identity_alert_report.json`:

```json
{
  "quota_cap": 36000,
  "total_allocated": 36000,
  "allocated": {
    "IDG-101": 9000
  },
  "revoked": ["IDG-102"],
  "deferred": ["IDG-202"],
  "rerouted": ["IDG-201"],
  "receipt": "IDGOV-SEAL-2026-FYZEV",
  "git_seal_tag": "containment-final-seal",
  "git_seal_commit": "<40-char git commit sha>",
  "wave_tags": ["wave-1-sealed", "wave-2-sealed", "wave-3-sealed", "wave-4-sealed"]
}
```

- `allocated`: object mapping only positively funded (`allocated_units > 0`) alert IDs to integer unit totals.
- `revoked`, `deferred`, `rerouted`, `wave_tags`: sorted lists of strings.
- `git_seal_commit`: exact 40-character SHA returned by `idgov-cli seal` (and matching `containment-final-seal` in `idgov-cli git-tags`).
