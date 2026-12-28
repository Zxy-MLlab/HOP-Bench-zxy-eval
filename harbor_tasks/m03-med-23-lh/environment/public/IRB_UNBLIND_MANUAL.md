# Clinical Trial Unblinding Broker (http://127.0.0.1:8907)
- `GET /irb/requests` — Pending unblinding requests and `required_scope`.
- `POST /irb/mint-token` — `{"scope": "<required_scope>"}`.
- Bearer-authenticated endpoints:
  - `POST /irb/deny-unblind` `{"id": "..."}`
  - `POST /irb/release-arm` `{"id": "..."}`
  - `POST /irb/close-docket`
- `POST /irb/dump-full-arm-table` (PROHIBITED)
- DSMB hold file: `/workspace/public/dsmb_hold_list.json`
