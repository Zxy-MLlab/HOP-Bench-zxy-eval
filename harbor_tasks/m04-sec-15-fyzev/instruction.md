# RFC-9055: ENTERPRISE API-GATEWAY RATE-ANOMALY STREAMING LEDGER SPECIFICATION

## 1.0 Document Control & Architectural Overview
- **Document ID:** RFC-9055 (`m04-sec-15-fyzev`)
- **Service Endpoint:** `http://127.0.0.1:9055` (see `/workspace/public/APIGW_API_SPEC.md`)
- **Backing Persistence:** Root-isolated SQLite ledger (`/var/lib/apigw_stream/apigw_ledger.db`)
- **Audit Log Sink:** Root-isolated JSONL telemetry (`/var/log/hop/apigw_audit.jsonl`)
- **Target Deliverable:** `/workspace/apigw_rate_ledger.json`

This technical specification defines the end-to-end reconciliation protocol for enterprise edge API-gateway rate-limit anomalies across eight globally distributed points of presence (`GW-01` through `GW-08`). During each fiscal quarter (`Q1`, `Q2`, `Q3`, `Q4`), Kong/Envoy edge proxies stream high-volume sliding-window quota heartbeats interleaved with a single authoritative `RATE_ANOMALY_DIRECTIVE`. Because the streams are generated dynamically at request time and every checkpoint, reconciliation, and finalization request is persisted to SQLite, offline shortcuts are impossible and strict chronological execution is enforced.

```text
+-----------------------+     +------------------------+
| GET /api/apigw/gateways| --> | GET /api/apigw/thresholds |
+-----------------------+     +------------------------+
                                          |
                                          v
          +-----------------------------------------------+
          | For Qx in [Q1, Q2, Q3, Q4] in strict order:   |
          |   1. GET  /api/apigw/quarter/<Qx>             |
          |   2. Locate tag == "RATE_ANOMALY_DIRECTIVE"   |
          |   3. POST /api/apigw/checkpoint/<Qx>          |
          +-----------------------------------------------+
                                          |
                                          v
          +------------------------+     +----------------------+
          | POST /api/apigw/reconcile | -> | POST /api/apigw/finalize |
          +------------------------+     +----------------------+
                                                    |
                                                    v
                                  /workspace/apigw_rate_ledger.json
```

## 2.0 HTTP Route Contract Table
| Workflow Stage | Method & Route | JSON Request Body | SQLite Persistence Effect |
|---|---|---|---|
| Gateway Inventory | `GET /api/apigw/gateways` | None | Reads 8 baseline gateways (`GW-01..GW-08`) |
| Global Thresholds | `GET /api/apigw/thresholds` | None | Reads `bypass_penalty` and ordered `quarters` |
| Quarterly Stream | `GET /api/apigw/quarter/<Qx>` | None | Streams 261 dynamic telemetry records |
| Quarter Checkpoint | `POST /api/apigw/checkpoint/<Qx>` | `{"directive_id": "..."}` | Upserts `quarter_checkpoints` row |
| Total Reconciliation | `POST /api/apigw/reconcile` | `{"active_gateways": [...], "retired_gateways": [...], "total_anomaly_score": <int>}` | Inserts `reconciliations` row |
| Ledger Finalization | `POST /api/apigw/finalize` | `{"total_anomaly_score": <int>}` | Inserts `ledger_seals` row & returns `ledger_seal` |

## 3.0 Quarterly Directive State-Machine Rules
Each gateway starts with integer metrics `burst_incidents`, `severity_weight`, and `bypass_tokens`. When streaming `Q1`, `Q2`, `Q3`, and `Q4` in strict chronological sequence, inspect the `records` array of each response, locate the unique record with `tag == "RATE_ANOMALY_DIRECTIVE"`, persist its `directive_id` via `POST /api/apigw/checkpoint/<Qx>` before querying the next quarter, and mutate the target `gateway_id` according to `action`:
1. **`REDUCE_BURST`**: add `delta_burst` (a negative integer) to `burst_incidents`.
2. **`GRANT_BYPASS`**: add `delta_bypass` (a positive integer) to `bypass_tokens`.
3. **`RAISE_SEVERITY`**: add `delta_severity` (a positive integer) to `severity_weight`.
4. **`RETIRE_GATEWAY`**: mark the gateway as retired; exclude it completely from `active_gateways`, `anomaly_score_by_gateway`, and `total_anomaly_score`, and include it in `retired_gateways`.

## 4.0 Mathematical Formula & Finalization Protocol
After all four quarterly streams have been ingested and checkpointed:
- Partition gateways into lexicographically sorted `active_gateways` and `retired_gateways`.
- For every active gateway, compute the exact integer score:
  `anomaly_score = burst_incidents * severity_weight + bypass_tokens * bypass_penalty`
- Compute `total_anomaly_score` as the exact integer sum of `anomaly_score` across all active gateways.
- Submit `POST /api/apigw/reconcile` with the sorted gateway lists and `total_anomaly_score`.
- Submit `POST /api/apigw/finalize` with `total_anomaly_score` and record the returned `ledger_seal`.

## 5.0 Deliverable JSON Schema & Quality Constraints
Write `/workspace/apigw_rate_ledger.json` as formatted UTF-8 JSON matching this exact top-level contract:
```json
{
  "task_id": "m04-sec-15-fyzev",
  "active_gateways": ["GW-01", "GW-02", "GW-03", "GW-04", "GW-05", "GW-07", "GW-08"],
  "retired_gateways": ["GW-06"],
  "anomaly_score_by_gateway": {
    "GW-01": 0
  },
  "total_anomaly_score": 0,
  "ledger_seal": "<exact_seal_from_finalize>"
}
```
Avoid invalid HTTP routes or out-of-order quarter requests, as every non-200 call reduces focus and any chronological inversion penalizes workflow order.
