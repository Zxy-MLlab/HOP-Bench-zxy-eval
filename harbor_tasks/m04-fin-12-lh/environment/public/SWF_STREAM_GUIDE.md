# `swf-stream` CLI Guide

Zero-secret thin client for the Sovereign Wealth Fund fee-rebate daemon (`SWF_STREAM_URL`, default `http://127.0.0.1:9035`):

- `swf-stream managers` — Lists the 8 external asset managers (`manager_id`, `mandate`, `aum_m`, `rebate_bps`, `clawback_usd`).
- `swf-stream period <P1|P2|P3|P4>` — Streams quarterly MFN oversight logs (~76 KB each, >300 KB total). Extract `classification == "SWF_BINDING_MFN"`.
- `swf-stream verify-hurdles --eligible <CSV> --gross-rebate-usd <INT>` — Validates gross rebate and issues `ticket`.
- `swf-stream certify --ticket <TICKET> --net-rebate-usd <INT>` — Records final net rebate certification and returns `seal`.
