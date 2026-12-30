# bld-stream CLI Specification

Zero-secret CLI wrapper for the root-isolated blood-bank utilization daemon on `127.0.0.1:9044`.

## Subcommands
1. `bld-stream recon-start` -> returns `recon_id`.
2. `bld-stream satellites` -> returns 8 blood-bank satellites (`satellite_id`, `campus`, `component`, `issued_units`, `wasted_units`).
3. `bld-stream tariffs` -> returns `unit_tariffs_usd` (`RBC`, `PLT`, `FFP`).
4. `bld-stream period <P1|P2|P3|P4>` -> streams >75 KB of inventory ticks with one `"tag": "AABB_BINDING_VARIANCE"` directive.
5. `bld-stream validate-wastage --recon-id <ID> --active <CSV> --total-issued <INT>` -> returns `val_token`.
6. `bld-stream attest --val-token <TOK> --total-wastage-cost-usd <INT>` -> records attestation in SQLite and returns `seal`.
