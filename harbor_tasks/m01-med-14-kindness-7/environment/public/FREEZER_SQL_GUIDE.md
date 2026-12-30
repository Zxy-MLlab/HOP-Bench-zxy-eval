# Cold-Chain Freezer SQLite CLI (`freezer-sql`)
Step budget: **16 calls** | Max single allocation batch: **15 slots**
- `freezer-sql inspect` — Reads SQLite `racks` table (`allocated`, `target`, `deficit`).
- `freezer-sql allocate --rack <RACK-ID> --delta <1..15>` — Adds up to 15 slots per call without overshooting `target`.
- `freezer-sql lock` — Locks the converged allocation table once `total_deficit == 0`.
