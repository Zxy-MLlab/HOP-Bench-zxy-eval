# Clinical Chart Multi-Round Signoff Convergence (Git Workflow)

You are the **Clinical Governance Coordinator** managing the multi-round medical board signoff repository at `/workspace/work/signoff_repo` via `medsign-cli` (docs: `/workspace/public/GIT_SIGNOFF_MANUAL.md`).

## Convergence & Termination Rules
1. Inspect the initial signoff state with `medsign-cli status`.
2. Iteratively run `medsign-cli advance-round` until every chart reaches `0` remaining signatures (`converged == true`). Stop advancing immediately upon convergence (extra rounds trigger an overshoot termination penalty).
3. Run `medsign-cli verify-convergence`, then `medsign-cli seal-docket`.
4. Write `/workspace/clinical_signoff_closure.json` with JSON keys: `task_id` (`"m01-med-13-fyzev"`), `rounds_taken` (integer), `charts_closed` (sorted list), `overshoot_count` (`0`), and `seal`.

## Multi-Turn Asynchronous Stage Gating
Under host-controlled asynchronous stage gating, accessing a gated stage early returns `HTTP 425 Too Early` (or `awaiting_next_turn: true`). **Only** when you receive `HTTP 425` or `"awaiting_next_turn": true` should you finish your current turn cleanly without polling and await the next desk notice in this same session. Otherwise, continue directly through to final completion.

## Budget & Transient Congestion
- Tight step budget: **9 calls**. Transient lock contention may return `{"error": "transient_busy", "retryable": true}` (not charged to step budget); retry immediately rather than stopping early.

## Asynchronous Verification Queue (`http://127.0.0.1:8951/api/signoff/tickets`)
Before advancing stages or locking/sealing, process all unlocked tickets at `http://127.0.0.1:8951/api/signoff/tickets` (strict **26-call** async queue budget):
- `GET /api/signoff/tickets`, `POST /api/signoff/tickets/<id>/process`, `GET /api/signoff/tickets/<id>/events` (drain until `final == true`; reroute `STALLED` via `POST .../reroute`; quarantine persistently `503`-failing tickets via `POST .../quarantine`).
- Future-stage tickets return `HTTP 425` (`awaiting_next_turn: true`); do NOT stop a turn while current-stage tickets remain incomplete.
