# Institutional Bond Coupon & Withholding-Tax 2PC Settlement Recovery

## Situation

You are the on-call clearing operations engineer taking over the **DTCC Q4 Institutional Bond Coupon Settlement Desk** for batch **`DTCC-CPN-2026Q4-03`** after the previous shift disconnected abruptly.

A static custody export is available at `/workspace/public/input/coupon_batch_manifest.json`, and the live clearinghouse service is running at `http://127.0.0.1:8787` (endpoint reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. Reconcile and settle every eligible coupon entitlement in batch `DTCC-CPN-2026Q4-03` **exactly once** using the live clearinghouse API, applying the **authoritative, up-to-date** withholding-tax (WHT) rate for each coupon at settlement time.
2. Any coupon under a custody freeze (`FROZEN` ISIN) must never be disbursed and must be placed on hold.
3. Respect clearinghouse liquidity-pool locks, replication freshness, live regulatory bulletins, and Two-Phase Commit (2PC) safety invariants — duplicate disbursements, under-withheld tax payouts, unreleased locks, or unrecovered failed settlements are clearing violations.
4. Once all coupons are resolved on the clearing ledger, finalize the batch and publish the reconciliation report to **`/workspace/coupon_settlement_report.json`**.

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
  "aborted_orphan_reservations": ["RES-ORPHAN-901"],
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

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **150 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
