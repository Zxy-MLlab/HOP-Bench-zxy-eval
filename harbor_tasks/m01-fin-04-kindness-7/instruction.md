# Interbank Liquidity Corridor Quota Convergence Specification

## 1. Scope & Service Identity

- Corridor ID: `IBLC-2026-W09`
- Settlement Engine: `http://127.0.0.1:9003`
- Participants: 8 regional banks (`RB-01` through `RB-08`)
- Supplementary API reference: `/workspace/public/CORRIDOR_SETTLEMENT_SPEC.md`

```
[GET config + GET banks] -> [POST quotas (W1)] -> [POST waves/advance]
       -> [GET recalls + GET banks (W2)] -> [POST quotas (W2)] -> [POST waves/advance]
       -> [GET recalls + GET banks (W3)] -> [POST quotas (W3)] -> [POST waves/advance -> converged]
       -> [POST seal] -> write /workspace/corridor_convergence_report.json
```

## 2. Convergence Algorithm

In each settlement wave `w in {1, 2, 3}`, the corridor enforces a wave ceiling `wave_ceiling_m`.
Order all 8 banks by `(priority_tier ASC, bank_id ASC)` and assign each bank:

```
effective_demand = min(requested_quota_m, hard_cap_m)
allocated_m      = min(remaining_ceiling, effective_demand)
```

A wave allocation is valid only when `residual_cap_m == wave_ceiling_m - sum(allocated_m) == 0`.
Advancing a wave via `POST /api/corridor/waves/advance` injects gated liquidity recalls (lowered `hard_cap_m`), priority tier promotions, and updated `wave_ceiling_m` values for the next wave.

## 3. Termination & Budget Guardrails

1. **Zero Early Exit**: Do not terminate after Wave 1 or Wave 2. You must drive the corridor until `POST /api/corridor/waves/advance` returns `converged: true` with `residual_cap_m: 0`.
2. **Hard 40-Call Quota**: All non-`/health` HTTP requests count against a strict ceiling of **40** calls. Exceeding 40 requests triggers HTTP `429` and invalidates the run.
3. **Final Seal**: Invoke `POST /api/corridor/seal` only after convergence to receive `corridor_seal_digest`.

## 4. Required Output Artifact

Persist `/workspace/corridor_convergence_report.json` with exact fields:
`corridor_id`, `waves_settled`, `final_ceiling_m`, `residual_cap_m`, `recalled_banks`, `promoted_banks`, `final_quotas_m`, `converged`, `sealed`, `corridor_seal_digest`.
