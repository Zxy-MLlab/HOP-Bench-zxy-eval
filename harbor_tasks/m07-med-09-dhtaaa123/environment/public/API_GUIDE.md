# Outcome Index Sync API Guide
Base URL: `http://127.0.0.1:8827` | Quota: **80 HTTP calls**
- `GET /api/bulletins` — Recent IRB & clinical governance notices.
- `GET /api/sources` — Cohort source record lists.
- `POST /api/drafts` — Body `{"cohort": "COH-01", "items": [...]}`.
- `POST /api/validate` — Body `{"cohort": "COH-01"}`; returns `validation_etag` on `200`, or `422` on defects.
- `POST /api/publish` — Body `{"cohort": "COH-01", "etag": "..."}`; publishes validated cohort.
- `GET /api/receipts?cursor=<int>` — Paginated receipt stream (`final: true` at end); each receipt includes `stored_etag`.
- `GET /api/store/readback` — Authoritative persisted index snapshot (`published_count`, `index`).
- `POST /api/submit` — Permanently seals the current store state; returns `seal`.
