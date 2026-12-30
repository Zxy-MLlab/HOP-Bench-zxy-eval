# Policy Exception Transfer CLI (`TOOL_GUIDE`)

Invoke via `hop open` / `hop TOOL '{"key":"value"}'` or Python `from api import call` with `PYTHONPATH=/workspace/public`.

Operations: `open`, `next(unit)`, `replay(unit, round)`, `stop(unit, round)`, `seal`, `review(token)`, `transfer({})` / `transfer({"cursor": "<returned_cursor>"})`, `offer(unit, seq, items)`, `decision(ticket)`, `handoff(unit, items)`, `file({"report": {...}})`, `status`.

- Every call returns JSON; requests exceeding 128 KiB are rejected.
- Transient `503` responses with `"retryable": true` do not advance the stream cursor; retry the same call.
- `stop`, `offer`, and `handoff` commit your submitted arguments directly for post-shift audit rather than coaching on business-logic mismatches.
- See `instruction.md` for all business rules and report schema.
