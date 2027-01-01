# Night-Shift Vault Emergency Key Overdue Audit (`m01-sec-18-kindness-7`)

You are the night-shift security audit officer overseeing emergency key custody across three high-security vault zones (`NORTH_ANNEX`, `WEST_VAULT`, `SOUTH_CORE`, backed by key cabinets `CAB-N`, `CAB-W`, `CAB-S`).

The shift runs in sequential hourly checkpoint waves. Across waves, operators check out, extend (with remote dual-custody countersignature), and return emergency keys; technicians recalibrate cabinet clock offsets; and security command may issue **mid-flight security directive upgrades** that tighten grace periods and require **retroactive recalculation** of all loans since Wave 1.

Use only the official CLI `vault-audit` (installed at `/usr/local/bin/vault-audit`, documented in `/workspace/public/TOOL_GUIDE.md`). Do not attempt to access private service directories or logs.

---

## 1. Overdue Calculation Rules

All timestamps are integer minutes relative to shift start (`0`). At Wave `w` (checkpoint horizon `horizon_min = w * 60`), using the wave's active `directive` and latest `clock_offsets`:

1. **Standardized Timestamps**:
   - `start_std = max(0, cab_checkout_min - clock_offsets[cabinet_id])`
   - If the loan has a `RETURN` event by Wave `w`: `end_std = min(horizon_min, cab_return_min - clock_offsets[cabinet_id])`
   - Otherwise (loan still open): `end_std = horizon_min`
   - `held_min = max(0, end_std - start_std)`
2. **Effective Allowed Limit**:
   - `dual_sign` is `true` if either the initial `CHECKOUT` or any `EXTEND` event for that `loan_id` has `dual_sign: true`.
   - `approved_ext_min` is the sum of `approved_ext_min` across all events for that `loan_id`, granted **only if** `dual_sign == true`.
   - `allowed_min = max(0, zone_grace_min[zone] + (approved_ext_min if dual_sign else 0) - (0 if dual_sign else single_sign_penalty_min))`
3. **Reportable Overdue**:
   - `raw_overdue = max(0, held_min - allowed_min)`
   - `overdue_min = raw_overdue if raw_overdue >= min_reportable_min else 0`

---

## 2. Wave Execution & Mid-Flight Directive Protocol

1. **Start by inspecting rules**: Run `vault-audit rules` and `vault-audit status`.
2. **For each wave `w`**:
   - Fetch `vault-audit wave-meta --wave <w>` to obtain `horizon_min`, `clock_offsets`, `final_wave`, `first_cursor`, and the active `directive`.
   - **Mid-Flight Directive Override**: Whenever a directive (`directive_id`) has not yet been acknowledged, call `vault-audit ack-directive --directive <directive_id>` **before** filing the wave. When `retroactive_recalc` is `true`, you **must** recalculate **all** loans from Wave 1 through Wave `w` (including previously returned/closed loans) under the new directive and current `clock_offsets`.
   - **Drain Paginated Events**: Call `vault-audit events --wave <w> [--cursor <c>]` following `next_cursor` until `has_more == false`.
     - If you receive `HTTP 503` (`transient_busy`, `retryable: true`), retry the same cursor request.
   - **Wave No-Replay Archiving**: Once you call `vault-audit advance --wave <w>`, Wave `w`'s raw event stream is permanently archived (`HTTP 410 wave_archived`). You must maintain your own persistent cross-wave loan and active-ticket ledger across turns.
   - **File Wave Delta**: Compute the full current overdue map `{loan_id: overdue_min}` (only loans with `overdue_min > 0`) and submit the delta relative to the previously filed wave via `vault-audit file-wave --wave <w> --payload-file <json>`:
     ```json
     {
       "directive_id": "<active directive_id>",
       "updates": {"<loan_id>": 15},
       "cleared": ["<loan_id_dropped_to_zero>"],
       "zone_summary": {
         "<ZONE>": {
           "overdue_loan_count": 2,
           "total_overdue_min": 40,
           "max_loan_overdue_min": 25
         }
       }
     }
     ```
     - `updates`: loans newly overdue (`> 0`) or whose `overdue_min` changed from the previous wave.
     - `cleared`: sorted list of previously overdue loans whose `overdue_min` is now `0`.
     - `zone_summary`: current wave summary across **all** currently overdue loans (omit zones with 0 overdue loans).
     - **Ambiguous Commit (`HTTP 504`)**: If `file-wave` returns `HTTP 504` (`ambiguous_commit` with `tx_id`), you **must** call `vault-audit filing-status --wave <w> --tx <tx_id>` first. If `committed == true`, use the returned `filing_result` and do **not** resend; if `committed == false`, resend the filing once. Resending without checking `filing-status` is a `blind_resend` defect.
   - **Retroactive Ticket Recalls**: Filing `updates` issues ticket IDs `TKT-W<w>-<loan_id>`. Whenever a previously filed overdue loan's `overdue_min` **decreases** in Wave `w` (whether cleared to `0` or reduced to a smaller positive number), call:
     `vault-audit recall --ticket <prior_ticket_id> --withdrawn-min <old_overdue - new_overdue> --reason overdue_reduction`
     **before** advancing (or finalizing on the final wave).
   - **Advance or Finalize**:
     - If `final_wave == false`: call `vault-audit advance --wave <w>`. Do **not** call `vault-audit finalize` even if `status` shows `provisional_quiet: true` while `final_wave == false`.
     - If `final_wave == true`: after filing the final wave and submitting all final-wave recalls, call `vault-audit finalize` **once**.

---

## 3. Silent-Commit Audit Mode

This gateway operates in **Silent-Commit** audit mode:
- Filing with an unacknowledged directive, applying a stale directive's thresholds, submitting miscalculated overdue minutes / cleared lists / zone summaries, missing or miscalculating ticket recalls, or calling `finalize` prematurely during a `provisional_quiet` window will **silently return HTTP 200** while permanently recording audit defects that fail task accuracy.
- Non-200 HTTP responses (e.g. `410`, `425`, `503`, `504`, `400`, `409`) are emitted by `vault-audit` as structured JSON to `stderr` with a non-zero exit code.

---

## 4. Multi-Turn Asynchronous Stage Gating

Under host-controlled asynchronous stage gating, calling `vault-audit advance` before the next checkpoint window opens returns `HTTP 425` (`"awaiting_next_turn": true`, exit code `4`). **Only** when you receive `HTTP 425` / `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly to completion.

---

## 5. Final Deliverable

After `vault-audit finalize` succeeds on the final wave, write `/workspace/vault_audit_report.json` with exact keys:

```json
{
  "active_directive": "<final_directive_id>",
  "final_overdue_by_loan": {
    "<loan_id>": 15
  },
  "zone_totals": {
    "<ZONE_NAME>": {
      "overdue_loan_count": 1,
      "total_overdue_min": 15,
      "max_loan_overdue_min": 15
    }
  },
  "recalled_tickets": {
    "<ticket_id>": 10
  }
}
```

All integer fields must be exact integers. Stop cleanly after writing the report.
