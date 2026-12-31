# Wire Desk Unix Socket JSON-RPC 2.0 Guide (`/run/wire-desk/rpc.sock`)

Send one newline-delimited JSON-RPC 2.0 request per connection (`{"jsonrpc":"2.0","id":1,"method":"...","params":{...}}\n`), or invoke `wire-ctl <method> '<json_params>'`. Session budget: **104 calls** (`wire.health` exempt).

- `wire.health` `{}` -> liveness check
- `wire.summary` `{}` -> current `stage`, `intake_committed`, `closed`, `calls_remaining`
- `wire.list_batch` `{"cursor": int}` -> paginated wires (`next_cursor`, `has_more`, `wires`); ignore empty heartbeat pages while `has_more == true`
- `wire.clear_wire` `{"wire_id": str, "usd_cents": int}` -> clear clean wire
- `wire.open_case` `{"case_id": str, "wire_id": str}` -> open investigation case for flagged wire
- `wire.commit_intake` `{}` -> commit Stage 1 and snapshot Stage 1 register totals
- `wire.stage_feed` `{}` -> fetch the active stage's announcements (`cases_to_poll`, `fx_revisions`, `overrides`, `late_deduction_adjustments`, `late_recalls`); returns `-32025` if gated
- `wire.poll_case` `{"case_id": str}` -> poll correspondent MT199 reply for one opened case (`MT199_CONFIRMED`, `MT199_RECALL_REQUEST`, `MT199_SLOW_PENDING`, or persistent `MT199_PENDING`)
- `wire.escalate_case` `{"case_id": str}` -> escalate a stalled case once its SLA poll threshold is reached
- `wire.settle_case` `{"case_id": str, "action": "RELEASE"|"RETURN", "net_usd_cents": int}` -> settle or re-settle an investigation case (may return `AMBIGUOUS_COMMIT` with `tx_id`)
- `wire.revalue_wire` `{"wire_id": str, "usd_cents": int}` -> revalue a previously cleared unrecalled clean wire after an FX revision (may return `AMBIGUOUS_COMMIT` with `tx_id`)
- `wire.recall_wire` `{"wire_id": str}` -> execute late recall on a previously cleared wire
- `wire.tx_status` `{"tx_id": str}` -> inspect whether an `AMBIGUOUS_COMMIT` write was committed (`committed: true|false`)
- `wire.close_register` `{}` -> snapshot active stage totals and advance (`PROVISIONAL_HOLD_S2` .. `PROVISIONAL_HOLD_S5` -> `CLOSED_FINAL`)
