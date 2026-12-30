# DDOS Scrubbing Loop CLI Reference (`/usr/local/bin/ddos-loop`)

All commands print JSON to stdout and exit non-zero on validation or budget errors.

- `ddos-loop status` — Show incident ID, active round, fabric capacity (`480 Gbps`), free pool, calls used vs. `40`-call budget, `converged`, and `sealed`.
- `ddos-loop prefixes` — List all 8 protected prefixes with CIDR, role, `allocated_gbps`, `attack_gbps`, and status.
- `ddos-loop shifts` — List pending reclaim/assign directives for the active round only.
- `ddos-loop reclaim --prefix <PFX-ID> --gbps <INT>` — Return excess scrubbing Gbps from an over-provisioned prefix to the shared free pool.
- `ddos-loop assign --prefix <PFX-ID> --gbps <INT>` — Allocate scrubbing Gbps from the shared free pool to an under-mitigated prefix.
- `ddos-loop advance` — Validate current round balance and advance to the next attack-vector round (or converge after Round 3).
- `ddos-loop check-convergence` — Confirm all 8 prefixes are adequately mitigated and `ready_to_seal` is `true`.
- `ddos-loop seal` — Permanently seal the mitigation plan and return `mitigation_digest` plus the canonical `rebalance_log` and `final_allocations`.
