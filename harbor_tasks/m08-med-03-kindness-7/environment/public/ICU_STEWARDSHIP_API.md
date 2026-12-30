# ICU Antibiotic Stewardship 3-Shift API (`http://127.0.0.1:8964`)
- `GET /api/icu/opening` — Opening cumulative antibiotic mg per bed (DAY shift only; locked after DAY handoff).
- `GET /api/icu/orders/<DAY|EVENING|NIGHT>` — Active shift dosing orders. Apply `ADMINISTERED` and `RENAL_REDUCE`; ignore `HELD_PENDING_LAB`.
- `POST /api/icu/handoff` — `{"cumulative_mg": {...}, "parent_hash": "..."}`. Persists checkpoint, returns `checkpoint_hash`, and wipes `/workspace/work/`.
- `GET /api/icu/checkpoint/<DAY|EVENING|NIGHT>` — Reload persisted `cumulative_mg` and `checkpoint_hash`.
- `POST /api/icu/close` — `{"night_hash": "..."}` -> `seal`.
