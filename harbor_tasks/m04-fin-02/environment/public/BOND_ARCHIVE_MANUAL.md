# Corporate Bond Streaming Archive CLI (`bond-archive`)

- `bond-archive register` — Lists all 8 corporate bonds (`cusip`, `face_usd`, `coupon_bps`) and the 4 quarterly trustee archive volumes (`Q1`–`Q4`).
- `bond-archive volume --quarter <Q1|Q2|Q3|Q4>` — Streams the full quarterly trustee notice volume (~55 KB each; >220 KB across Q1–Q4). Look for `tag == "BINDING_ACTION"` (`COUPON_STEP`, `PARTIAL_CALL`, `DEFAULT_SUSPEND`).
- `bond-archive verify` — Confirms all quarterly actions have been reconciled before sealing.
- `bond-archive seal --total <int> --cusips <comma-sorted-active-cusips>` — Seals the annual coupon cycle and returns `seal`.
