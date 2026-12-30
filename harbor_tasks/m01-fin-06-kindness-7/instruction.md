# Branch FX Settlement Closing & Multi-Wave Clearing Loop

## Situation

You are closing end-of-day FX settlements across 3 regional treasury branches (`BR-EU`, `BR-APAC`, `BR-NA`) via the clearing service at `http://127.0.0.1:8790` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. Drain each branch's paginated FX feed until fully converged, deduplicating entries by `tx_id` (retaining highest `rev`, excluding `cancelled == true`). Convert each active entry's foreign cents `amount_fc` using integer floor `floor(amount_fc * rate_pct / 100)`, and seal each branch.
2. After all branches are sealed, process the central FX corrections queue through to final settlement, resolving any special netting or unprocessable-item conditions appropriately.
3. Drain every generated clearing ticket's asynchronous settlement event stream until `final == true`, apply posted deltas to branch totals, close the global clearing cycle, and write **`/workspace/fx_closing_report.json`**.

## Deliverable Schema (`/workspace/fx_closing_report.json`)

```json
{
  "sealed_totals_cents": {"BR-APAC": 0, "BR-EU": 0, "BR-NA": 0},
  "adjusted_totals_cents": {"BR-APAC": 0, "BR-EU": 0, "BR-NA": 0},
  "quarantined_corrections": ["..."],
  "offset_corrections": ["..."],
  "settled_tickets": ["..."]
}
```

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **65 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.

## Multi-Turn Asynchronous Stage Gating

When operating under host-controlled asynchronous stage gating, attempting to access the next wave/round before the clearing desk releases it returns `HTTP 425 Too Early` (indicating that the current stage is awaiting desk handoff). When you receive `425`, commit your current stage cleanly and **end your turn without polling** — the clearing desk will deliver the next stage notice in this same session.
