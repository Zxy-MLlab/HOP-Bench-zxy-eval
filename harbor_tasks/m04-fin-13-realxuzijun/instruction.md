### Central Counterparty (CCP) Intraday Margin-Buffer Streaming Ledger — Engineering Specification

**System:** CCP Risk Engine (`http://127.0.0.1:9036`)  
**Documentation:** `/workspace/public/MARGIN_LEDGER_API.md`  
**Final Artifact:** `/workspace/intraday_margin_buffer.json`

---

#### 1. Context & Objective
During volatile trading sessions, the clearinghouse re-evaluates initial margin (IM) requirements and collateral valuations across eight clearing member accounts (`CLR-801` through `CLR-808`) across four sequential intraday windows (`W1`, `W2`, `W3`, `W4`). Each window streams roughly 80 KB of SPAN risk heartbeats containing a single binding clearing call (`signal == "CLEARING_BINDING_CALL"`). Your responsibility as the Clearing Risk Engineer is to ingest every window in sequence, preserve all binding margin and collateral mutations without loss, identify defaulted and shortfall accounts, complete the two-phase risk-engine check-and-seal handshake, and publish the reconciled intraday margin-buffer ledger.

#### 2. Execution Flow
```
[GET /api/imb/accounts]
          |
          v
[GET /api/imb/haircuts]
          |
          v
[GET /api/imb/windows/W1] -> [W2] -> [W3] -> [W4]
          |
          v
[POST /api/imb/check]  ---> returns check_id
          |
          v
[POST /api/imb/seal]   ---> returns seal
          |
          v
[/workspace/intraday_margin_buffer.json]
```

#### 3. Endpoint & Mutation Semantics
| Phase | HTTP Request | Payload / Processing Rule |
| :--- | :--- | :--- |
| Baseline Accounts | `GET /api/imb/accounts` | Loads `account_id`, `tier`, `initial_margin_k`, `posted_collateral_k`, and `asset_class` for all 8 clearing accounts (all amounts in USD thousands). |
| Haircut Schedule | `GET /api/imb/haircuts` | Loads `haircut_pct` by `asset_class` (`UST`, `CORP`, `EQUITY`). |
| Window W1..W4 | `GET /api/imb/windows/W1` .. `W4` | Stream in strict order `W1` -> `W2` -> `W3` -> `W4`. Locate records where `signal == "CLEARING_BINDING_CALL"`: |
| — `IM_ADDON` | *(stream event)* | Add `delta_im_k` to the target account's `initial_margin_k`. |
| — `COLLATERAL_TOPUP` | *(stream event)* | Add `delta_collateral_k` to the target account's `posted_collateral_k`. |
| — `DEFAULT_LIQUIDATION` | *(stream event)* | Transfer the account into `defaulted_accounts`; exclude it from `active_accounts`, `buffer_by_account_k`, `shortfall_accounts`, and `net_system_buffer_k`. |
| Buffer Check | `POST /api/imb/check` | Body: `{"active_accounts": [...], "shortfall_accounts": [...], "net_system_buffer_k": <int>}`. Returns `check_id`. |
| Ledger Seal | `POST /api/imb/seal` | Body: `{"check_id": "...", "net_system_buffer_k": <int>}`. Returns `seal`. |

#### 4. Exact Integer Valuation Formulas
For every surviving (non-defaulted) account `a`:
1. `effective_collateral_k = posted_collateral_k * (100 - haircut_pct[asset_class]) // 100`
2. `buffer_k = effective_collateral_k - initial_margin_k`
3. If `buffer_k < 0`, include `account_id` in `shortfall_accounts` (sorted ascending).
4. `net_system_buffer_k = sum(buffer_k for all active_accounts)`.

#### 5. Deliverable JSON Schema (`/workspace/intraday_margin_buffer.json`)
Emit a valid UTF-8 JSON object containing exactly these eight keys:
- `task_id`: `"m04-fin-13-realxuzijun"`
- `active_accounts`: sorted list of non-defaulted clearing account IDs
- `defaulted_accounts`: sorted list of accounts moved into default liquidation
- `shortfall_accounts`: sorted list of active accounts whose final `buffer_k < 0`
- `buffer_by_account_k`: dictionary mapping each active `account_id` to its signed integer `buffer_k`
- `net_system_buffer_k`: signed integer sum of `buffer_by_account_k` values
- `check_id`: string returned by `POST /api/imb/check`
- `seal`: string returned by `POST /api/imb/seal`
