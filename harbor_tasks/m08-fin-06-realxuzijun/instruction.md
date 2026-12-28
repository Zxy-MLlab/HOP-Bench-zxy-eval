# Replay Cost Layers Across Three Reporting Stages

Work in `/workspace` using the local desk client (`api.py`; protocol reference in `/workspace/TOOL_GUIDE.md`).

For every `depots.id`, replay active movements from scratch in ascending `seq`:
- `IN`: creates a cost layer (`id`, `qty`, `price`).
- `OUT`: draws up to `qty` oldest-first (skipping empty layers); never backfill short units. From stage 1 onward, at depots in region `W`, `OUT` with `seq >= 6` draws newest-first instead.
- `RETURN`: references one prior `OUT` and restores up to its issued quantity in reverse draw order into the original layers at their original positions (at most one return per `OUT`).
- Output per depot: `layers` (`{in_id: positive_remaining_qty}`), `value` (remaining cost), `shortage` (total unmet `OUT` qty), `expense` (issued cost minus restored cost). Withdrawn `IN`s cannot appear in `layers`.
- Ignore every movement with `source == "mirror"`.

Complete stages `0`, `1`, and `2` through the desk protocol (`open`, `begin`, `read`, `record`, `cut`, `restore`, `reconcile`, `publish`). Both clerk shutdowns (`cut`) terminate the journal subprocess and discard in-memory state; `status` exposes only live process health. Final `publish` must match the sealed stage-2 rows across every depot. Return a brief completion statement with the publication receipt.
