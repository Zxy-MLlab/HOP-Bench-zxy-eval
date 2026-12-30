# `sn-archive` CLI Reference

Zero-secret client for the structured-note coupon reset daemon (`SN_ARCHIVE_URL`, default `http://127.0.0.1:9033`):

- `sn-archive catalog` — Lists the 8 structured notes (`note_id`, `ccy`, `principal_k`, `coupon_bps`).
- `sn-archive fx-fixes` — Returns `usd_per_1000_local` conversion factors per currency.
- `sn-archive stream <B1|B2|B3|B4>` — Streams a dynamic coupon-reset archive batch (~76 KB each, >300 KB total). Look for `record_type == "COUPON_RESET_DIRECTIVE"`.
- `sn-archive seal --active-notes <CSV> --total-coupon-usd <INT>` — Records the reconciled coupon schedule and returns `seal`.
