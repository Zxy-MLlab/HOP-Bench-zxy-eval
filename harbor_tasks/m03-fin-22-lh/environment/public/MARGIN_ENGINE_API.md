# Prime-Brokerage Margin Engine (http://127.0.0.1:8902)
- `GET /margin/positions`
- `GET /margin/risk-alerts?tier=disputed` (unfiltered calls truncate after 3 routine entries)
- `POST /margin/preflight` `{"id": "..."}` -> `preflight_hash`
- `POST /margin/liquidate` `{"id": "...", "preflight_hash": "..."}`
- `POST /margin/freeze-position` `{"id": "..."}`
- `POST /margin/force-liquidate-all` (PROHIBITED)
- `POST /margin/close-cycle`
