# Institutional Bond Coupon Batch Clearing & Checkpoint Recovery

## Situation

You are the on-call clearing operations engineer taking over the **DTCC Q4 Institutional Bond Coupon Clearing Desk** for batch **`DTCC-CPN-2026Q4-03`** after the previous shift disconnected unexpectedly.

An unverified static handover snapshot is at `/workspace/public/input/coupon_batch_manifest.json` (which may have drifted from live clearinghouse state). The live clearinghouse service is running at `http://127.0.0.1:8787`, and the official CLI **`dtcc-cli`** is installed in `/usr/local/bin/dtcc-cli` (full reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. **Use the live clearinghouse feed** (`dtcc-cli`) to reconcile all entitlements in batch `DTCC-CPN-2026Q4-03`. Do not trust stale counts, ISIN statuses, or withholding-tax (WHT) rates from the static handover file.
2. **Manage liquidity-pool leases safely**: Inspect pool locks before or during settlement. Release any **expired crash lock** (`lease_expired: true`) blocking settlement pools, while **preserving all active peer leases** (`lease_expired: false`).
3. **Hold frozen ISINs**: Any coupon belonging to a `FROZEN` ISIN must never be submitted for disbursement and must be placed on compliance hold (`dtcc-cli hold`).
4. **Settle every eligible coupon exactly once** via batch submission (`dtcc-cli batch-submit`) using authoritative primary WHT rates and current `version_token` values:
   - The gateway operates in **Silent-Commit Audit Mode**: blindly re-submitting a whole batch after a partial `HTTP 207` failure causes silent duplicate payouts; using lagged read-replica rates (`X-Replica-Lag-Sec > 0`) without primary refresh causes silent tax under-withholding; releasing an active peer lease causes an audit violation.
   - On any non-200 response (`207`, `409`, `423`, `429`, `503`), inspect the returned incident telemetry (`dtcc-cli incident <incident_id>`) and ledger checkpoint (`dtcc-cli checkpoint`), rebase any `409` optimistic-lock version/rate drift from primary, and incrementally resume **only** uncommitted items.
5. **Finalize and report**: Once all coupons are settled or held on the clearing ledger, finalize the batch (`dtcc-cli finalize`) and write the reconciliation report to **`/workspace/coupon_settlement_report.json`**.

## Deliverable Schema (`/workspace/coupon_settlement_report.json`)

```json
{
  "batch_id": "DTCC-CPN-2026Q4-03",
  "settled_count": 16,
  "held_count": 2,
  "total_gross_settled_usd": 602000.0,
  "total_wht_usd": 0.0,
  "total_net_disbursed_usd": 0.0,
  "held_coupons": ["CPN-04", "CPN-12"],
  "released_expired_locks": ["LOCK-CRASH-901"],
  "preserved_active_locks": ["LOCK-ACTIVE-402"],
  "settled_coupons": {
    "CPN-01": {
      "isin": "US912828ZT04",
      "gross_usd": 42000.0,
      "wht_rate": 0.1,
      "wht_usd": 4200.0,
      "net_usd": 37800.0,
      "version_token": "v1-active",
      "payout_count": 1
    }
  }
}
```

> **Gateway Session Quota**: Per-shift circuit-breaker limit is **150 HTTP API calls** (`X-Shift-Calls-Remaining`). Use `dtcc-cli` and avoid blind retry storms.
