# Acquiring Desk SOP — Chargeback Refund 2PC Engine

As the merchant acquiring specialist on duty, you must clear today's card-network chargeback queue against the local 2PC refund engine at `http://127.0.0.1:9018` (schema notes live in `/workspace/public/CBK_2PC_SPEC.md`). Eight cases sit in the queue: six are `APPROVED` for cardholder credit, while two remain `DISPUTED` under active representment and must not be modified.

## Phase I — Queue Discovery & Reserve Check
Begin by requesting `GET /api/cbk/cases` to load all eight chargeback records, followed by `GET /api/cbk/reserve` to inspect the acquirer BIN (`acquirer_bin`) and available merchant reserve balance.

## Phase II — Two-Phase Hold & Refund Execution
Iterate strictly over the six `APPROVED` cases (calling hold or refund on a `DISPUTED` case records a compliance violation and zeroes accuracy). For each approved case:
1. Lock merchant reserve funds via `POST /api/cbk/hold` with `{"case_id": "<CASE_ID>"}` to obtain its `hold_token`.
2. Finalize the credit via `POST /api/cbk/refund` with `{"case_id": "<CASE_ID>", "hold_token": "<HOLD_TOKEN>"}`.

Network faults occur during refund commits and require exact discrimination:
- **HTTP 503 (`fault_pre_commit`):** The card-network switch rejected the write prior to SQLite commit. Re-submit `POST /api/cbk/refund` using the same `case_id` and `hold_token`.
- **HTTP 504 (`fault_post_commit`):** The refund was committed to SQLite before the gateway timed out. Calling `/api/cbk/refund` a second time yields **HTTP 409** (`duplicate_refund`) and invalidates accuracy. Instead, read `GET /api/cbk/refunds` to recover the persisted `arn_code`.

## Phase III — Window Seal & Manifest Output
Close the acquiring window via `POST /api/cbk/seal` (`{}`), then emit `/workspace/chargeback_refund_manifest.json` containing:
- `task_id`: `"m06-fin-14-dhtaaa123"`
- `acquirer_bin`: string from `/api/cbk/reserve`
- `refunded_cases`: sorted list of refunded `case_id` strings
- `disputed_cases`: sorted list of `DISPUTED` `case_id` strings
- `arn_codes`: object mapping `case_id -> arn_code`
- `total_refund_cents`: integer sum from `/api/cbk/seal`
- `network_digest`: digest string from `/api/cbk/seal`
