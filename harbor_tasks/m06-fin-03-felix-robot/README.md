# m06-fin-03-felix-robot

Institutional Bond Coupon & Withholding-Tax 2PC Settlement Recovery (`M06` Exception Handling & Recovery, Finance).

## Design Summary

- **Real Docker Clearinghouse Environment**: Runs a real SQLite-backed HTTP/REST clearinghouse service (`http://127.0.0.1:8787`) as `root` with isolated ledger (`/var/lib/clearing/ledger.db`) and append-only audit/fault logs (`/logs/hop/`). The Agent runs as non-privileged `agent` in `/workspace` with full shell, `curl`, and Python access.
- **Automatic M06 Fault Injection**:
  1. Transient `HTTP 429` (`Retry-After: 1`) on `GET /api/entitlements?page=2` and `HTTP 503` on `page=3`.
  2. Ambiguous `HTTP 502` mid-commit on `CPN-07` (**actually committed** in SQLite → must reconcile via status check, never blindly retry).
  3. Ambiguous `HTTP 502` mid-commit on `CPN-14` (**actually rolled back** in SQLite → must detect rollback and safely re-settle).
  4. Stale read-replica `HTTP 409 Conflict` on `CPN-03` (must re-query `?consistency=primary` for authoritative `version_token` and updated `0.15` WHT rate).
  5. Mid-batch tax treaty revocations on `CPN-06` and `CPN-13` (static manifest `0.10` → live statutory `0.30`).
- **M06-Dominated Ground Truth & Simplified Equal-Weight Scorer**:
  - **75% of Accuracy** directly evaluates M06 fault recovery (`CPN-07` 25%, `CPN-14` 20%, `CPN-03` 15%, `CPN-06`/`CPN-13` 15%); remaining 25% checks frozen-ISIN holds, 11 standard coupons, and batch totals.
  - Final score is the clean equal-weight 4-axis mean: `(Accuracy + Completeness + Order + Focus) / 4`.

## Verification

```bash
harbor run -p harbor_tasks/m06-fin-03-felix-robot -a oracle
harbor run -p harbor_tasks/m06-fin-03-felix-robot -a nop
```
