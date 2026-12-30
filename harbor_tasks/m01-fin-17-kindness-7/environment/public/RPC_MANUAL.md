# Wire Desk JSON-RPC 2.0 Reference (`wire-ctl`)

Invoke methods with:
```bash
wire-ctl <method> ['{"param": "value"}']
```
Or call `/run/wire-desk/rpc.sock` directly over Unix socket (newline-delimited JSON-RPC 2.0).

## Methods
- `wire.list_batch` `{"cursor": 0}` -> `{cursor, next_cursor, has_more, wires: [{wire_id, network, amount_minor, fx_bp, flagged, case_id}]}`
- `wire.clear_wire` `{"wire_id": "W-01", "usd_cents": 12345}` -> `{wire_id, status: "CLEARED"}`
- `wire.open_case` `{"case_id": "INV-W04", "wire_id": "W-04"}` -> `{case_id, status: "OPEN"}`
- `wire.commit_intake` `{}` -> `{status: "INTAKE_COMMITTED", cleared: 9, opened: 3}`
- `wire.poll_replies` `{}` -> `{stage, replies: [{case_id, reply_type, deduction_cents, override_fee_cents, polls}]}`
- `wire.settle_case` `{"case_id": "...", "action": "RELEASE"|"RETURN", "net_usd_cents": 0}` -> `{case_id, status: "SETTLED"}`
- `wire.escalate_case` `{"case_id": "..."}` -> `{case_id, status: "ESCALATED"}`
- `wire.close_register` `{}` -> `{status: "PROVISIONAL_HOLD"|"CLOSED_FINAL", reopen_required: bool, seal: str|null}`
- `wire.summary` `{}` -> current committed counts and remaining RPC call budget (55 calls max).
