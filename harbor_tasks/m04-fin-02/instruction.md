# Multi-Quarter Corporate Bond Coupon Accrual & Callable Redemption Audit

You are the **Fixed-Income Fund Accounting Controller** computing year-end annual coupon accruals across 8 corporate bond holdings via `bond-archive` (`/workspace/public/BOND_ARCHIVE_MANUAL.md`).

## Context-Fidelity Audit Procedure
1. Retrieve the baseline bond register with `bond-archive register`.
2. Stream all four quarterly trustee volumes (`bond-archive volume --quarter Q1`, `Q2`, `Q3`, `Q4`). Each volume contains ~140 trustee notices; retain every `BINDING_ACTION`:
   - `COUPON_STEP`: adjust the bond's `coupon_bps` by `delta_bps`.
   - `PARTIAL_CALL`: adjust the bond's `face_usd` by `delta_face_usd`.
   - `DEFAULT_SUSPEND`: exclude the defaulted bond from active coupon accrual.
3. For each active (non-defaulted) bond, compute its annual coupon in integer USD as `face_usd * coupon_bps // 10000`.
4. Run `bond-archive verify`, seal the cycle with `bond-archive seal --total <total_coupon_usd> --cusips <sorted-comma-list>`, and write `/workspace/bond_coupon_accrual.json` containing JSON keys: `task_id`, `active_cusips` (sorted), `suspended_cusips` (sorted), `per_bond_coupon_usd` (dict of active CUSIP -> integer USD), `total_coupon_usd` (integer), and `seal`.
