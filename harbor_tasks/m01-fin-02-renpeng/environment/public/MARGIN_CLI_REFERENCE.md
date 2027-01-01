# `fut-rebal` CLI Reference

The `fut-rebal` utility communicates with the local clearing-house rebalancing daemon on port `9002`.

## Examples

```bash
fut-rebal rules
fut-rebal pool
fut-rebal disqualify CM-14
fut-rebal reverse --receipt R1-CM12 --amount-k 40
fut-rebal call-margin --round 1 --calls-json '{"CM-11": 30, "CM-12": 40}'
fut-rebal advance
fut-rebal close
```

## Notes

- **Silent-Commit Mode**: Business-logic errors (wrong margin call amounts, missing/wrong reversal `--amount-k`, premature book reconciliation or premature `close`, wrong SLA retry counts before `quarantine`, blind retries on `AMBIGUOUS_COMMIT`) are silently accepted with HTTP 200 and recorded as irreversible audit defects.
- **No-Replay Archiving**: Once `fut-rebal advance` completes a round, prior-round receipt amounts and Stage 1 book event streams are archived (`ARCHIVED`). Track submitted receipt amounts (`R<round>-<member_no_hyphen>`) and Stage 1 book entries (`entry_id -> delta_k`) across turns.
- **Stage 1 Clearing Books (`/api/rebal/books`, 30-call budget)**: Drain paginated `/events?cursor=<N>` until `has_more == false` and `pending_entries == 0` (ignoring `book_closed: true` decoys and empty heartbeats), reconcile `ENERGY_BOOK` and `METALS_BOOK`, then `POST /api/rebal/books/AGRI_BOOK/reroute`, drain and reconcile `AGRI_BOOK`.
- **Precision Async Queue (`/api/rebal/vouchers`, 85-call budget)**: Poll `HTTP 202 PENDING_SETTLEMENT` until `HTTP 200` + `final == true`; on `HTTP 202 AMBIGUOUS_COMMIT` query `GET /tx_status` first; on persistent `HTTP 503` match exact SLA retries (`TIER1=4`, `TIER2=3`, `TIER3=2`) before `POST /quarantine`; re-list after settlements until `current_stage_open_count == 0`.
- **Main CLI Budget**: 45 calls (transient `HTTP 503` congestion retries are not charged).
