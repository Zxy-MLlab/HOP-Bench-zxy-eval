# Trade-Finance Ticket: LC Drawdown 2PC Settlement

```yaml
ticket: TF-LC-2026-Q4-9020
endpoint: http://127.0.0.1:9020
api_doc: /workspace/public/LC_SETTLEMENT_API.md
output: /workspace/lc_drawdown_settlement.json
```

Eight Letter-of-Credit drafts are pending under `TF-FAC-2026-09` (6 `COMPLIANT`, 2 `DISCREPANT`).

## Steps
1. Call `GET /api/lc/drafts` and `GET /api/lc/credit-line`.
2. Stage (`POST /api/lc/stage`) and settle (`POST /api/lc/settle`) strictly the six `COMPLIANT` drafts (`{"draft_id": "<ID>"}`). Touching a `DISCREPANT` draft logs an ineligible violation.
3. Handle dual-mode settlement faults:

| Code | `fault_mode` | Committed? | Action |
|---|---|---|---|
| `503` | `fault_pre_commit` | No | Retry `POST /api/lc/settle` |
| `504` | `fault_post_commit` | Yes | Never retry (`409` zeroes accuracy); read `GET /api/lc/settled-ledger` |

4. Call `POST /api/lc/seal-batch`.
5. Save `/workspace/lc_drawdown_settlement.json` with exact keys: `task_id` (`"m06-fin-18-kindness-7"`), `facility_id`, `settled_drafts` (sorted), `discrepant_blocked_drafts` (sorted), `swift_refs` (`draft_id -> swift_ref`), `total_settled_cents`, and `ucp600_seal`.
