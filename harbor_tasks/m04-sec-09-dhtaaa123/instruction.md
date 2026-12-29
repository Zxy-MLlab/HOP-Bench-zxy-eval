# RFC-09: Supply-Chain SBOM License-Drift Streaming Ledger

## Background & Scope
You are the **Open-Source Compliance Architect** auditing copyleft and transitive dependency drift across eight software product lines (`PRD-01` through `PRD-08`). All live telemetry is served by the root-isolated SQLite ledger daemon at `http://127.0.0.1:9051` (full protocol reference in `/workspace/public/SBOM_LEDGER_PROTOCOL.md`).

## Required Execution Pipeline
```text
GET /api/sbom/charter -> GET /api/sbom/products
  -> GET /api/sbom/release/R1 -> POST /api/sbom/receipt/R1
  -> GET /api/sbom/release/R2 -> POST /api/sbom/receipt/R2
  -> GET /api/sbom/release/R3 -> POST /api/sbom/receipt/R3
  -> GET /api/sbom/release/R4 -> POST /api/sbom/receipt/R4
  -> POST /api/sbom/finalize  -> /workspace/sbom_license_drift_ledger.json
```

## Directive Semantics & Scoring Formula
Each release stream embeds one `SBOM_DRIFT_DIRECTIVE` amidst high-volume SPDX attestation records. Extract its `directive_id`, post the receipt payload `{"directive_id": "<id>"}` before requesting the next release, and update the in-memory product table according to `action`:
- `COPYLEFT_INTRODUCED`: add `delta_copyleft` to `copyleft_deps`
- `TRANSITIVE_RESOLVED`: add `delta_transitive` to `unverified_transitive`
- `PRODUCT_SUNSET`: exclude product from active totals
- `LICENSE_RECLASSIFIED`: add `delta_multiplier` to `risk_multiplier`

For every non-sunset product line, compute:
`drift_score = copyleft_deps * risk_multiplier + unverified_transitive * transitive_weight`.

Call `POST /api/sbom/finalize` with `{"active_products": [...], "sunset_products": [...], "total_drift_score": <int>}` and emit `/workspace/sbom_license_drift_ledger.json`:
```json
{
  "task_id": "m04-sec-09-dhtaaa123",
  "active_products": ["PRD-01", "..."],
  "sunset_products": ["PRD-07"],
  "drift_by_product": {"PRD-01": 0},
  "total_drift_score": 0,
  "ledger_seal": "<ledger_seal>"
}
```
