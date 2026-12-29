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
