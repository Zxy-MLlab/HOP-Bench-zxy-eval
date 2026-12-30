# Yield-Curve Stream API (`http://127.0.0.1:8798`) — Hard Quota: 74 HTTP Calls

- `GET /health` -> health check (exempt from budget)
- `GET /stream/quotes?cursor=0..` -> Stage 1 paginated NDJSON quote lines (`next_cursor`, `eof`, `lines`)
- `POST /register/snapshot` `{"medians_bp": {...}, "inverted_spreads": [...]}` -> commit Stage 1
- `GET /stream/corrections` -> Stage 2 dealer corrections (`425` if gated)
- `POST /quotes/{quote_id}/revalidate` `{}` -> revalidate flagged quote (`503` on poison outlier; `202` -> `200 CONFIRMED` on slow-confirm quote)
- `POST /quotes/{quote_id}/quarantine` `{}` -> quarantine poison outlier after exact `sla_tier` consecutive 503 count (`PRIMARY: 4`, `SECONDARY: 3`, `REGIONAL: 2`)
- `GET /register/tx_status?stage=<K>` -> check commit outcome after `202 AMBIGUOUS_REGISTER` (`committed`)
- `POST /register/reconcile` `{"medians_bp": {...}, "inverted_spreads": [...]}` -> commit Stage 2 (may return `202 AMBIGUOUS_REGISTER`)
- `GET /stream/auction_close` -> Stage 3 auction-close revisions & flagged quotes (`425` if gated)
- `POST /register/reconcile_auction` `{"medians_bp": {...}, "inverted_spreads": [...]}` -> commit Stage 3
- `GET /stream/repo_fix` -> Stage 4 central-bank repo revisions & flagged quotes (`425` if gated)
- `POST /register/reconcile_repo` `{"medians_bp": {...}, "inverted_spreads": [...]}` -> commit Stage 4 (may return `202 AMBIGUOUS_REGISTER`)
- `GET /stream/fed_omo` -> Stage 5 Fed OMO revisions & flagged quotes (`425` if gated)
- `POST /register/reconcile_omo` `{"medians_bp": {...}, "inverted_spreads": [...]}` -> commit Stage 5
- `GET /stream/late_retraction` -> Stage 6 historical retractions (`REVERT_TO_STAGE` / `UPDATE`, `425` if gated)
- `POST /register/verify_close` `{}` -> slow finality poll (`202` x2, `200 ready=true` on 3rd call)
- `POST /register/seal` `{"medians_bp": {...}, "inverted_spreads": [...]}` -> final immutable seal (`SEALED`)
