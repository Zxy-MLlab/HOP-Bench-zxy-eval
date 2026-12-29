# Structured-Note Coupon Reset CLI Runbook

Operate `/usr/local/bin/sn-archive` (docs: `/workspace/public/SN_ARCHIVE_CLI.md`) to reconcile USD annual coupons across notes `SN-401`..`SN-408`.

```bash
sn-archive catalog
sn-archive fx-fixes
sn-archive stream B1
sn-archive stream B2
sn-archive stream B3
sn-archive stream B4
sn-archive seal --active-notes <SORTED_CSV> --total-coupon-usd <INT>
```

### Rules
- From each streamed batch (`B1`..`B4`), extract records where `record_type == "COUPON_RESET_DIRECTIVE"`:
  - `STEP_UP` / `STEP_DOWN` adjust `coupon_bps` by `delta_bps`.
  - `PRINCIPAL_AMORTIZE` adjusts `principal_k` by `delta_principal_k`.
  - `BARRIER_KNOCKOUT` excludes the note from `active_notes`.
- Surviving note USD coupon: `(principal_k * coupon_bps * usd_per_1000_local) // 10000`.
- Write `/workspace/structured_note_resets.json` with keys `task_id`, `active_notes`, `knocked_out_notes`, `coupon_usd_by_note`, `total_coupon_usd`, and `seal`.
