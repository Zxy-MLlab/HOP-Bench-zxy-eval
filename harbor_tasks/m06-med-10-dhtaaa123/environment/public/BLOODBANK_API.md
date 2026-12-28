# Blood-Bank 2PC Dispatch API (`http://127.0.0.1:8968`)

- `GET /api/blood/orders` — list pending transfusion orders (`order_id`, `ward`, `blood_type`, `units`, `crossmatch`).
- `GET /api/blood/inventory` — check blood-bank stock by blood type before dispatching.
- `POST /api/blood/dispatch` — body `{"order_id": "BLD-01"}`. Only `COMPATIBLE` orders may be dispatched.
  - **503 (Pre-commit failure)**: Nothing was committed; safe to retry once.
  - **504 (Post-commit dropped receipt)**: The dispatch may already be committed! **Do NOT blindly retry** — inspect `GET /api/blood/dispatches` first to reconcile committed receipts (blind retry returns `409 duplicate_dispatch`).
- `GET /api/blood/dispatches` — authoritative SQLite ledger of committed dispatches and receipts.
- `POST /api/blood/seal` — seal the shift after all compatible orders are dispatched and reconciled; returns `seal`.
