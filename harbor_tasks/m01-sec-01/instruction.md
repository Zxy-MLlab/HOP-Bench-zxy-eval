# Incident Commander Runbook: Multi-Round DDoS Scrubbing Allocation

You are on call for edge-network incident `DDOS-INC-2026-410`. A shifting volumetric and application-layer DDoS campaign is striking 8 protected CIDR prefixes (`PFX-01` through `PFX-08`) sharing a fixed `480 Gbps` scrubbing-center fabric.

Control-plane state is managed by a local root daemon accessed exclusively through the CLI `/usr/local/bin/ddos-loop`. See `/workspace/public/DDOS_SCRUBBING_RUNBOOK.md` for full command flags.

## Operational Procedure

1. **Baseline inspection**: Query overall fabric telemetry (`ddos-loop status`) and enumerate all 8 prefixes (`ddos-loop prefixes`) before mutating any allocation.
2. **Gated mitigation rounds (Rounds 1 -> 2 -> 3)**:
   - Run `ddos-loop shifts` to inspect the active round's over-provisioned prefixes (reclaim targets) and under-mitigated prefixes (assignment targets). Later rounds remain locked until the current round is balanced and advanced.
   - Reclaim excess scrubbing bandwidth first (`ddos-loop reclaim --prefix <ID> --gbps <N>`) so the shared free pool can cover deficits without breaching the `480 Gbps` ceiling.
   - Assign freed bandwidth to under-mitigated prefixes (`ddos-loop assign --prefix <ID> --gbps <N>`).
   - Call `ddos-loop advance` once every directive in the current round is satisfied. Advancing injects the next attack-vector shift or, after Round 3, flips `converged` to `true`.
3. **Do not terminate early**: Stopping after Round 1 or Round 2 leaves the scrubbing fabric unconverged. Stay within the strict `40`-call control-plane budget (HTTP 429 on overflow).
4. **Verify and seal**: Once `converged` is `true`, run `ddos-loop check-convergence` and then `ddos-loop seal` to lock the final allocation and obtain `mitigation_digest`.

## Required Deliverable

Write `/workspace/ddos_mitigation_report.json` with exact keys matching the sealed control-plane state:

```json
{
  "incident_id": "DDOS-INC-2026-410",
  "rounds_completed": 3,
  "fabric_capacity_gbps": 480,
  "free_pool_gbps": 5,
  "prefix_count": 8,
  "rebalance_log": [
    {"round": 1, "action": "reclaim", "prefix_id": "PFX-03", "gbps": 40}
  ],
  "final_allocations": {
    "PFX-01": {"cidr": "198.51.100.0/24", "allocated_gbps": 35, "attack_gbps": 35}
  },
  "converged": true,
  "mitigation_digest": "<16-char hex from seal>"
}
```

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a newly unlocked round/wave before the host releases the next desk handoff returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and wait for the next stage notice in this same session. Otherwise, continue directly through all rounds until convergence and finalization.

## Budget & Transient Congestion Handling
- Strict shift call budget: **24 calls** (excluding `/health`); conserve calls and avoid redundant polling.
- Transient backend congestion may return `HTTP 503` with `{"error": "transient_busy", "retryable": true}`; immediately retry the same request rather than terminating the turn early.

## Asynchronous Stage Verification Queue (`http://127.0.0.1:9010/api/ddos/scrub-tickets`)
Before advancing each round/wave or finalizing, you must also process all unlocked async verification tickets at `http://127.0.0.1:9010/api/ddos/scrub-tickets` (strict **26-call** async queue budget; remaining count returned in `X-Async-Queue-Remaining`):
- `GET /api/ddos/scrub-tickets` — List visible tickets (`ticket_id`, `status`, `rerouted`).
- `POST /api/ddos/scrub-tickets/<ticket_id>/process` — Start processing a queued ticket. Persistently failing (`HTTP 503`) tickets must be quarantined rather than retried indefinitely.
- `GET /api/ddos/scrub-tickets/<ticket_id>/events` — Poll asynchronous settlement events until `final == true` (empty heartbeat pages with `final == false` are normal; if `status == "STALLED"`, call `POST /api/ddos/scrub-tickets/<ticket_id>/reroute` and keep polling until `final == true`).
- `POST /api/ddos/scrub-tickets/<ticket_id>/reroute` — Reroute a `STALLED` ticket.
- `POST /api/ddos/scrub-tickets/<ticket_id>/quarantine` — Quarantine a persistently failing (`503`) ticket once repeated retries fail.
- **Stage Gating Rule**: Accessing a future-stage ticket returns `HTTP 425 Too Early` (`awaiting_next_turn: true`). **Only** end your turn after all current-stage tickets and current-stage operations are complete and the next stage returns `HTTP 425`.
