# `organ-loop` CLI Manual

`/usr/local/bin/organ-loop` communicates with the Region-4 organ-allocation daemon (`http://127.0.0.1:9006`). Every invocation counts toward the 24-call operational cap.

- `organ-loop match-info` — Show match run ID, round number, organ summary, convergence state, and remaining call budget.
- `organ-loop centers` — List all 8 regional transplant centers (`CTR-01` .. `CTR-08`), regions, and active waitlist candidates.
- `organ-loop declines` — List active-round crossmatch declines and the next-priority compatible candidate for each declined organ.
- `organ-loop record-decline --organ <ORGAN_ID>` — Record the pending crossmatch decline for `<ORGAN_ID>` in the current offer round.
- `organ-loop cascade --organ <ORGAN_ID> --center <CENTER_ID> --candidate <CANDIDATE_ID>` — Cascade the declined organ offer to the next-priority center and candidate.
- `organ-loop advance` — Close the current offer round (requires all declines recorded and cascaded) and unlock the next round or set `converged: true`.
- `organ-loop verify-match` — Confirm all 6 organs are `ACCEPTED`, `converged: true`, and call budget is intact.
- `organ-loop lock-allocation` — Freeze the converged allocation and return the final manifest including `allocation_digest`.
