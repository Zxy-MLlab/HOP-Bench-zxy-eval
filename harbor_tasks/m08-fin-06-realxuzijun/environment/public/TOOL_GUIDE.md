# Local interface

Run `python3 api.py open` or `python3 api.py status` in `/workspace`, or `python3 api.py OP '{"field":"value"}'`, or import `from api import call`. The service listens on `http://127.0.0.1:8765/call` (payload < 250000 bytes).

Successful calls return `node`, `receipt`, and `data`. Each workflow step succeeds only once. `status` returns live health only (`stage`, `clerk_alive`, `clerk_pid`, `state`, `awaiting_restore`). Use exact ID casing, JSON integers for counts/amounts, and ascending Unicode sort for lists. Do not inspect service internals, logs, solutions, or tests.

# Journal desk protocol

Three stages (`0`, `1`, `2`) run within one business session across two clerk subprocess shutdowns (`cut`):
1. `open()` once; `begin(ticket=open receipt)` at stage 0, `begin(ticket=latest restore receipt)` at stages 1–2.
2. Read every named stream via `read(ticket=begin receipt, stream, index=0)` incrementing `index` until `data.last` (pass `cursor=previous page receipt` after index 0). Stage 0 is the base; later stages are patches (`tombstone=true` deletes that `id`; any other active item replaces/inserts; ignore `source="mirror"`).
3. `record(ticket=begin receipt, tails, rows, changed)` once per stage (`tails` maps stream names to final read receipts; `changed` is the sorted list of output IDs differing from the previous sealed stage, all IDs at stage 0). Append-only.
4. After stages 0 and 1, call `cut(stamp=record receipt)`. After the subprocess exits, call `restore(session=<original session ID>, digest=<cut data.digest>, cut=<cut receipt>)`.
5. After `record` at stage 2, call `publish(seals={"restore:2": ..., "record:2": ...}, rows=...)`.

## Reconciliation certificates (`reconcile`)

Canonical JSON is `json.dumps(obj, sort_keys=True, separators=(",", ":"))` (UTF-8); digests are lowercase 64-hex SHA-256.
- **Stage 1** (after reading all stage-1 pages, before `record:1`): `reconcile(ticket=<restore:1 receipt>, plan={"stage": 1, "pre_cut_record0_sha256": <sha256 of canonical record:0 rows>, "streams": <sorted merged fragment stream names>, "segment_counts": {<stream>: <len(stage0_fragment[s]) + len(restore1_fragment[s])>}, "depot_totals": {<depot>: {"value": <int>, "expense": <int>}}})`.
- **Stage 2** (after `restore:2`, before `begin:2`): `reconcile(ticket=<restore:2 receipt>, plan={"stage": 2, "pre_cut_record1_sha256": <sha256 of canonical record:1 rows>, "pre_cut_record1_changed": <record:1 changed list>, "prior_cut_digest": <cut:1 data.digest>})`.

Invalid certificates return `"recovery certificate mismatch"` and may be retried (reducing focus).
