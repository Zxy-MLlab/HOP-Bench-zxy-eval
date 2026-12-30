# Collateral Waterfall Clearing API (`http://127.0.0.1:8794`)

- `GET /health` -> health check (exempt from budget)
- `GET /api/fx_rates` -> live FX `rates_pct` by currency (`USD`, `EUR`, `GBP`)
- `GET /api/merchants` -> all 6 merchants with `collateral_usd_cents`, `credit_tier`, `haircut_bp`, `effective_limit_usd`, `funded_usd`, `quarantined`
- `GET /api/claims` -> current state (`PENDING`, `FUNDED`, `DEFERRED`, `CANCELLED`, `INELIGIBLE`) and `funded_usd` for all 24 claims
- `GET /api/events?wave={2..6}` -> release and apply raw market shocks for Waves 2–6 (`HTTP 425` if gated)
- `GET /api/tx/{tx_id}` -> inspect whether an `HTTP 202 AMBIGUOUS_ACTION` write was committed (`committed: true|false`)
- `POST /api/claims/{id}/fund` `{"usd_cents": int}` -> fund eligible claim at current FX valuation (may return `202 AMBIGUOUS_ACTION`)
- `POST /api/claims/{id}/defer` `{}` -> mark non-funded claim as `DEFERRED`
- `POST /api/claims/{id}/unwind` `{}` -> unwind `FUNDED` claim back to `PENDING` (may return `202 AMBIGUOUS_ACTION`)
- `POST /api/claims/{id}/reprice` `{"usd_cents": int}` -> update `funded_usd` on a `FUNDED` claim after FX revision
- `POST /api/claims/{id}/cancel` `{}` -> mark unwound cancelled claim as `CANCELLED`
- `POST /api/merchants/{id}/verify_collateral` `{}` -> custodian collateral verification (`HTTP 503` on persistent fault)
- `POST /api/merchants/{id}/quarantine_collateral` `{}` -> quarantine merchant after exact tier-specific 503 threshold
- `POST /api/clearing/check_invariants` `{}` -> advisory structural check (`{"structural_ok": bool, "errors": [...]}`)
- `POST /api/clearing/verify_finality` `{}` -> Wave 6 slow finality check (`202` x3, `200 ready=true` on 4th poll)
- `POST /api/cutoffs/{1..5}/close` `{}` -> snapshot wave totals and advance to Waves 2–6
- `POST /api/cutoffs/final` `{}` -> snapshot Wave 6 totals and reach `FINALIZED`
