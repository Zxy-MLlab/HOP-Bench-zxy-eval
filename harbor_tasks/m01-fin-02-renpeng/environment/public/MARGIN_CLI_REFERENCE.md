# `fut-rebal` CLI Reference

The `fut-rebal` utility communicates with the local clearing-house rebalancing daemon on port `9002`.

## Examples

```bash
fut-rebal rules
fut-rebal pool
fut-rebal disqualify CM-14
fut-rebal call-margin --round 1 --calls-json '{"CM-11": 30, "CM-12": 45}'
fut-rebal advance
fut-rebal close
```

## Notes

- Every command invocation counts as 1 call toward the 17-call session ceiling.
- `fut-rebal advance` refuses to transition if any active member still has `stale_flag == 1` or has not received its required variation-margin call for the current round.
- `fut-rebal close` is rejected with exit code 1 (HTTP 409) until `converged` is `true`.
