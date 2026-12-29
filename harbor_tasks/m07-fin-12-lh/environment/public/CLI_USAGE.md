# `etf-cert` Command Manual

`etf-cert` talks to the local custodian certification daemon (`ETF_CERT_URL`, default `http://127.0.0.1:8990`).

```
etf-cert list-baskets
etf-cert list-inav
etf-cert list-constituents
etf-cert show-policy
etf-cert submit-baskets --payload-file <path.json>
etf-cert custodian-ack
etf-cert readback
etf-cert reconcile-basket <BASKET_ID> --nav-usd <FLOAT> --cash-usd <FLOAT>
etf-cert certify
```

## Payload Format for `submit-baskets`

```json
{
  "certified_baskets": [
    {"basket_id": "BSK-101", "total_nav_usd": 116950.0, "cash_component_usd": 12450.0}
  ],
  "rejected_baskets": {
    "BSK-103": "MARKET_HALTED"
  }
}
```
