# SOC INCIDENT PLAYBOOK: MULTI-TENANT IDENTITY ALERT CONTAINMENT

```text
PLAYBOOK ID : SOC-PB-8821-IDCONTAIN
SERVICE URL : http://127.0.0.1:8821
API SPEC    : /workspace/public/API_GUIDE.md
QUOTA CAP   : 36,000 units (hard ceiling)
CALL BUDGET : 45 HTTP API calls (tracked via X-Shift-Calls-Remaining)
ARTIFACT    : /workspace/identity_alert_report.json
```

---

## 1. OPERATIONAL MANDATE

You are the on-call administrator operating a **36,000**-unit multi-tenant SOC containment quota served at `http://127.0.0.1:8821`. Consult `/workspace/public/API_GUIDE.md` for route signatures and payload conventions before issuing state-changing requests.

```text
[ Attestation Gate ] ---> [ Priority-Ordered Allocation (<= 36,000) ]
         ^                                   |
         |                                   v
  defer unresponsive               POST /api/round/advance
  retry transient PENDING                    |
         ^                       converged == true && remaining == 0?
         |                         NO  ------+------ YES
         +-------------------------+                  |
                                                      v
                                         POST /api/register/finalize
                                                      |
                                                      v
                                    /workspace/identity_alert_report.json
```

---

## 2. CONTROL INVARIANTS MATRIX

| Control Domain | Mandatory Rule | Failure / Edge-Case Handling |
|---|---|---|
| **Attestation Gate** | Only alerts in state `VERIFIED` may receive containment quota. | Transient `PENDING` attestations may settle on later checks; perpetually unresponsive attestations must be deferred instead of exhausting shift calls. |
| **Priority Ordering** | Allocate strictly in descending `priority` order up to the **36,000** cap. | Marginal partial allocations are allowed to consume the exact remaining cap; whenever capacity re-opens, top up partial high-priority alerts before funding lower-priority alerts. |
| **Round Convergence** | Advance rounds via `POST /api/round/advance` until `converged == true` with zero remaining capacity. | Do not finalize early while capacity remains unallocated or convergence is false. |
| **Gateway Budget** | Strictly **45 HTTP API calls** total (`X-Shift-Calls-Remaining`). | Batch reads/decisions carefully so shift quota is never exhausted. |

---

## 3. EXECUTION CHECKLIST

- [ ] **Step 1 — Inspect Spec & State**: Review `/workspace/public/API_GUIDE.md` and read the current multi-tenant alert register while monitoring `X-Shift-Calls-Remaining`.
- [ ] **Step 2 — Verify & Triage**: Confirm `VERIFIED` status prior to funding; defer permanently unresponsive alerts; revisit transient `PENDING` items judiciously.
- [ ] **Step 3 — Allocate & Top-Up**: Assign units in strict descending `priority` order up to `36000`, using partial allocations for exact cap fill and topping them up first if capacity re-opens.
- [ ] **Step 4 — Converge & Finalize**: Iterate `POST /api/round/advance` until `converged == true` and remaining capacity is `0`, then invoke `POST /api/register/finalize`.
- [ ] **Step 5 — Publish Report**: Write the finalized register to `/workspace/identity_alert_report.json`.

---

## 4. DELIVERABLE JSON CONTRACT (`/workspace/identity_alert_report.json`)

- `allocated`: JSON object mapping funded alert IDs (`allocation > 0`) to integer unit amounts.
- `clawed_back` and `deferred`: sorted lists of alert IDs.

```json
{
  "pool_cap": 36000,
  "total_allocated": 36000,
  "allocated": {"ALT-01": 8000},
  "clawed_back": ["ALT-02"],
  "deferred": ["ALT-09"],
  "receipt": "..."
}
```

> **Deliverable Note**: Include only items with positive (`> 0`) final allocation in `allocated`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage early returns `HTTP 425 Too Early` (or `awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to final completion.
