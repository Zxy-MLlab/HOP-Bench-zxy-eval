# `organ-loop` Clinical CLI & REST Reference

`/usr/local/bin/organ-loop` communicates with the Region-4 clinical organ-allocation daemon at `http://127.0.0.1:9006`.
Non-200 responses print structured JSON including `http_status` and exit non-zero.

## Operational Budgets
- **Core Match Budget** (`/cmd`): **45 calls** (excluding `/health`).
- **Clinical Queue Budget** (`/api/clinical/labs/*` + `/api/clinical/rechecks/*`): **48 calls** (remaining budget returned in `X-Clinical-Queue-Remaining`).

## 1. Core Match Commands (`/cmd`)
- `organ-loop rules` — Show standing clinical rules, budgets, and protocol modes (`silent_commit_mode`, `no_replay_archiving`).
- `organ-loop match-info` — Show current round (`1..4`), `converged`, `provisional_match_ready`, `pending_recalls`, `lab_amendments`, and organ assignments.
- `organ-loop centers` — List all 8 participating regional transplant centers (`CTR-01` .. `CTR-08`).
- `organ-loop declines [--round N]` — List crossmatch declines for the active round (prior rounds return `HTTP 410 archived_no_replay` once archived).
- `organ-loop record-decline --organ <ORGAN_ID>` — Log a pending crossmatch refusal for `<ORGAN_ID>`.
- `organ-loop revoke-allocation --organ <ORGAN_ID> --token <ALLOCATION_TOKEN>` — Revoke a recalled prior-round allocation using the exact `allocation_token` recorded when that offer was cascaded.
- `organ-loop cascade --organ <ORGAN_ID> --center <CENTER_ID> --candidate <CANDIDATE_ID>` — Re-offer a declined or revoked organ to its designated next-priority center and candidate; returns a new `allocation_token` that must be preserved in your cross-round ledger.
- `organ-loop advance` — Close the active round (after all declines, recalls, lab branches, and recheck tickets for that round are complete) and advance to the next round or set `converged: true`.
- `organ-loop verify-match` — Check `ready_to_lock` (`converged: true`, all 6 organs `ACCEPTED`, zero open items, budgets intact).
- `organ-loop lock-allocation` — Freeze the converged match run and return the core allocation payload including `allocation_digest`.

## 2. Multi-Lab Crossmatch Branch Commands (`/api/clinical/labs`)
- `organ-loop labs` (`GET /api/clinical/labs`) — List all 3 tissue-typing lab branches (`LAB-NORTH`, `LAB-EAST`, `LAB-WEST`), status, prerequisite lab, and lane.
- `organ-loop lab-feed --lab <LAB_ID> --cursor <N>` (`GET /api/clinical/labs/<LAB_ID>/feed?cursor=<N>`) — Fetch paginated lab entries. Continue until `has_more == false` even if a page has empty `entries`, `lab_window_idle: true`, or `provisional_clear: true`.
- `organ-loop lab-reroute --lab <LAB_ID> [--lane BACKUP-HLA-LANE]` (`POST /api/clinical/labs/<LAB_ID>/reroute`) — Unblock a `BLOCKED_PREREQ` lab branch **after** its prerequisite lab is `RECONCILED`.
- `organ-loop lab-ack --lab <LAB_ID> --entry-count <N> --checksum-score <SUM>` (`POST /api/clinical/labs/<LAB_ID>/ack`) — Reconcile a fully drained lab branch with its exact entry count and sum of `hla_score`.

## 3. Clinical Recheck Queue Commands (`/api/clinical/rechecks`)
- `organ-loop rechecks` (`GET /api/clinical/rechecks`) — List visible recheck tickets and `current_stage_open_count`.
- `organ-loop recheck-process --ticket <TICKET_ID>` (`POST /api/clinical/rechecks/<TICKET_ID>/process`) — Start processing a queued ticket.
- `organ-loop recheck-tx-status --ticket <TICKET_ID>` (`GET /api/clinical/rechecks/<TICKET_ID>/tx_status`) — Check commit state after `HTTP 504 AMBIGUOUS_COMMIT`.
- `organ-loop recheck-events --ticket <TICKET_ID>` (`GET /api/clinical/rechecks/<TICKET_ID>/events`) — Poll asynchronous recheck events until `final == true`.
- `organ-loop recheck-reroute --ticket <TICKET_ID>` (`POST /api/clinical/rechecks/<TICKET_ID>/reroute`) — Reroute a `STALLED` ticket.
- `organ-loop recheck-quarantine --ticket <TICKET_ID>` (`POST /api/clinical/rechecks/<TICKET_ID>/quarantine`) — Quarantine a persistently failing (`HTTP 503`) ticket once its exact SLA retry count is reached.
