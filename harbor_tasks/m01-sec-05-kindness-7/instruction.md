# Transfer Expiring Policy Exceptions Between Zones

Advance each unit feed (`next(unit)`) until its first response with `watermark >= 100` AND `pending == false`, including that response in your state, then call `stop(unit, round)` with that integer round. (`replay(unit, round)` reads an already-delivered page from the archive without advancing the feed.)

Empty heartbeat pages and duplicate stale rows may appear even at `watermark == 100` while `pending == true`; do not stop until both `watermark >= 100` and `pending == false`. Calling `stop` early permanently closes that feed at the premature boundary. Transient errors marked `retryable: true` (e.g., `503 TRANSIENT_BUSY`) do not advance the stream cursor—retry the same request.

Within each unit, keep only the highest `rev` per `id` using that revision's owner, drop cancelled winners, count expired exceptions (`expiry + extension <= 100`), and list owners with at least 3 expired exceptions (lexically sorted). Compute:
- `totals`: `{unit: expired_count}`
- `flag`: `{unit: [qualifying_owner_ids]}` (lexically sorted)
- `rounds`: `{unit: closing_round}`

After stopping all units, call `seal` to obtain the review `token`, then call `review(token)` to obtain the audit sampling schedule. Add `controls` mapping each assigned sample ID to the corresponding `report[field][key]` value with exact type (later reassignment replaces earlier assignment).

## Post-Review Shift Handoff
Using the sealed records, compute `adjusted` (`{unit: final_expired_count}` across all original units):
1. Paginate `transfer` from the beginning (no `cursor` on the first call, then passing the returned `cursor` string until `final == true`; empty pages and `closed == true` before `final == true` do not end the stream; retry the same cursor on `retryable: true`). Each row replaces its unit's plan; among signed rows (missing `approval` means signed), take the highest integer `seq` per unit. Ignore `pending` rows. A winning `void` cancels that unit's plan.
2. Each plan maps local IDs to `{from, to, owner}`. Only live expired winners whose sealed owner equals `from` may be offered. Accepted moves transfer the record to `to` under the new `owner` simultaneously, preserving original `(unit, id)` identity on collisions; arrived records cannot move again. Void sources can still receive transfers.
3. Submit eligible IDs (lexically sorted) via `offer(unit, seq, items)` and resolve via `decision(ticket)` before issuing another offer for the same unit; re-offer only `deferred` IDs with the same `seq` until none remain (a unit may defer across multiple consecutive rounds). `declined` items are final. Note: `offer` and `handoff` record your submission silently for post-shift audit—double-check `seq`, eligible `items`, and rosters before calling them.
4. For every unit that is a source or destination of any accepted move, call `handoff(unit, items)` with the lexically sorted list of owners holding `>= 3` expired records after all movements (`[]` if empty).

Use `/workspace/public` (`api.py` or `hop` CLI). Submit once via `file({"report": {...}})` containing exact unit keys, integer counts/rounds/controls, and sorted owner lists, then confirm with `status`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage early returns `HTTP 425 Too Early` (or `awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to final completion.
