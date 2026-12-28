# Tiered Service Fee Retroactive Reconciliation & Multi-Volume Offset — API Guide

Base URL: `http://127.0.0.1:8822`
Session call quota: **56 HTTP requests** (excluding `/health`).

## Endpoints
- `GET /api/docs/meta` — `total_pages` (12) and `entity_ids` (24).
- `GET /api/docs/page?page=<1..12>` — Narrative entries for the page.
- `POST /api/reconcile/submit` — Body: `{"entity_id": "...", "final_value": <int>}`. Irreversible.
- `POST /api/reconcile/attest-spillover` — Body: `{"entity_ids": [...]}`. Attests spillover-receiving entity IDs.
- `GET /api/reconcile/summary` — Read back submitted values.
- `POST /api/reconcile/finalize` — Finalize ledger.
