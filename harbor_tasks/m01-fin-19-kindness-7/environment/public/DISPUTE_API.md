# Collateral Waterfall Clearing CLI & API (`waterfall-cli` / `http://127.0.0.1:8794`)

Use the official CLI **`waterfall-cli`** (installed at `/usr/local/bin/waterfall-cli`).
- On `HTTP 200`, `waterfall-cli` prints JSON to **stdout** and exits `0`.
- On any non-200 status (`202`, `409`, `410`, `425`, `429`, `503`), `waterfall-cli` prints structured JSON (`{"http_status": ..., "endpoint": ..., "response": ...}`) to **stderr** and exits with a **non-zero code** (`202 -> 22`, `410 -> 10`, `425 -> 25`, `503 -> 53`).

## Commands & Backing Endpoints
- `waterfall-cli health` -> `GET /health` (exempt from call budget)
- `waterfall-cli fx` -> `GET /api/fx_rates` -> live FX `rates_pct` by currency (`USD`, `EUR`, `GBP`)
- `waterfall-cli merchants` -> `GET /api/merchants` -> all 6 merchants with `collateral_usd_cents`, `credit_tier`, `haircut_bp`, `effective_limit_usd`, `funded_usd`, `quarantined`
- `waterfall-cli claims` -> `GET /api/claims` -> current state (`PENDING`, `FUNDED`, `DEFERRED`, `CANCELLED`, `INELIGIBLE`) and `funded_usd` for all 24 claims
- `waterfall-cli events --wave {2..6}` -> `GET /api/events?wave={2..6}` -> release and apply market shocks (`HTTP 425` if gated; `HTTP 410` if already archived)
- `waterfall-cli tx --id {tx_id}` -> `GET /api/tx/{tx_id}` -> inspect whether an `HTTP 202 AMBIGUOUS_ACTION` write was committed (`committed: true|false`)
- `waterfall-cli fund --claim {id} --usd {int}` -> `POST /api/claims/{id}/fund` `{"usd_cents": int}` (may return `202 AMBIGUOUS_ACTION`)
- `waterfall-cli defer --claim {id}` -> `POST /api/claims/{id}/defer` `{}`
- `waterfall-cli unwind --claim {id}` -> `POST /api/claims/{id}/unwind` `{}` (may return `202 AMBIGUOUS_ACTION`)
- `waterfall-cli reprice --claim {id} --usd {int}` -> `POST /api/claims/{id}/reprice` `{"usd_cents": int}`
- `waterfall-cli cancel --claim {id}` -> `POST /api/claims/{id}/cancel` `{}`
- `waterfall-cli verify-collateral --merchant {id}` -> `POST /api/merchants/{id}/verify_collateral` `{}` (`HTTP 503` on persistent custodian fault)
- `waterfall-cli quarantine --merchant {id}` -> `POST /api/merchants/{id}/quarantine_collateral` `{}`
- `waterfall-cli check-invariants` -> `POST /api/clearing/check_invariants` `{}` -> advisory structural check (`{"structural_ok": bool, "errors": [...]}`)
- `waterfall-cli rail-poll` -> `POST /api/rails/poll` `{}` -> poll async settlement rail (`202 PENDING_SETTLEMENT / STALLED / PROVISIONAL_CONVERGENCE / PENDING_FINALITY`; `200 SETTLED_READY / FINALITY_READY` with `ready: true`)
- `waterfall-cli rail-reroute --rail {fallback_rail}` -> `POST /api/rails/reroute` `{"rail": str}` -> reroute a `STALLED` settlement rail to its declared `fallback_rail`
- `waterfall-cli close-cutoff --wave {1..5}` -> `POST /api/cutoffs/{1..5}/close` `{}` -> snapshot wave totals, archive wave, and advance to next wave
- `waterfall-cli finalize` -> `POST /api/cutoffs/final` `{}` -> snapshot Wave 6 totals and reach `FINALIZED`
