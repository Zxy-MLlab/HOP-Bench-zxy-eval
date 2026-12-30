# SBOM License-Drift Ledger HTTP API (`http://127.0.0.1:9051`)

- `GET /api/sbom/charter` — returns `transitive_weight` and release order `["R1", "R2", "R3", "R4"]`.
- `GET /api/sbom/products` — returns baseline product lines (`product_id`, `name`, `copyleft_deps`, `risk_multiplier`, `unverified_transitive`).
- `GET /api/sbom/release/<R1|R2|R3|R4>` — streams CycloneDX/SPDX package diff telemetry containing one `SBOM_DRIFT_DIRECTIVE`.
- `POST /api/sbom/receipt/<R1|R2|R3|R4>` — records directive receipt (`{"directive_id": "..."}`) in SQLite.
- `POST /api/sbom/finalize` — finalizes the ledger (`{"active_products": [...], "sunset_products": [...], "total_drift_score": <int>}`) and returns `ledger_seal`.
