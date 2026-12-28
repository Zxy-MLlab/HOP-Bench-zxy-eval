# m06-sec-07-kindness-7

Audit Archive Allocation Recovery After Interrupted Handover (`M06` Exception Handling & Recovery, Security).

- Real SQLite-backed HTTP/REST vault service (`http://127.0.0.1:8789`, `/var/lib/archive/vault.db`), zero-spoiler error handling.
- M06 faults: prior-shift partial commit on `ARC-N1`, silent lagged approval replica (`X-Replica-Lag-Sec: 180`) + stale committed MiB requiring CAS `amend` on `ARC-N2`, `429` + partial-commit `503` on `ARC-N3` (commits 2 of 3 shards before failing), concurrent standby peer `409 Conflict` with stale/queued handoff decoys on `ARC-N4`.
- 80% of Accuracy directly evaluates M06 fault recovery; simplified equal-weight 4-axis scorer.
