# Enterprise SOC Triage CLI Playbook (`soc-loop`)

All shift ledger operations go through `/usr/local/bin/soc-loop`, which communicates over a local Unix domain socket (`/run/soc-loop/daemon.sock`) with the privileged SOC triage daemon.

Non-200 responses emit structured JSON (`{"status_code": ..., "error": ...}`) to `stderr` and exit with a non-zero exit code (`2` for `425 Too Early`, `1` for all other errors).

## Read Subcommands
- `soc-loop health` — Checks daemon IPC readiness (exempt from call budget).
- `soc-loop shift-info` — Returns `shift_id`, `current_wave`, `max_waves` (4), `epoch`, `state_etag`, `total_capacity` (110), `call_budget` (60), `calls_used`, `pending_revocations`, `pending_fps`, `imbalanced_pods`, `provisional_balanced`, `converged`, `closed`, `silent_commit_mode`, and `no_replay_mode`.
- `soc-loop pods` — Lists all 8 regional SOC pods with `analyst_capacity`, `active_alerts`, `overload` (`active_alerts - analyst_capacity`), plus current `epoch` and `state_etag`.
- `soc-loop fp-queue` — Lists false-positive dismissal bulletins unlocked in the current triage wave (archived prior waves are not shown).
- `soc-loop fp-history [--wave <N>]` — Queries archived prior-wave bulletins. Under No-Replay Archiving (`no_replay_mode: true`), returns `410 wave_archived_no_replay`.
- `soc-loop revocations` — Lists retroactive SIEM rule revocation directives unlocked in the current wave (`revocation_id`, `wave_num`, `fp_id`, `reason`, `status`). Archived metadata (`source_pod`, `rule_id`, `dismissed_alerts`) is NOT repeated here.
- `soc-loop verify-queue` — Reports `converged`, `provisional_balanced`, `unresolved_fps`, `pending_revocations`, `imbalanced_pods`, and `ready_to_close`.

## Mutating Subcommands (All Require Current `--epoch` and `--etag`)
Every mutating command rotates `state_etag` and returns the fresh `epoch` and `state_etag` in its JSON response. Every wave transition also increments `epoch` (`+100`) and rotates `state_etag`.

- `soc-loop revoke-fp --revocation <REV_ID> --fp <FP_ID> --source-pod <POD> --rule-id <RULE_ID> --alerts <N> --epoch <E> --etag <ETAG>`
  Applies a retroactive revocation directive using the exact `source_pod`, `rule_id`, and `dismissed_alerts` recorded from the original wave, restoring `+N` active alerts onto `source_pod`.
- `soc-loop dismiss-fp --fp <FP_ID> --epoch <E> --etag <ETAG>`
  Dismisses an active-wave FP bulletin, reducing `active_alerts` on `source_pod` by `dismissed_alerts`.
- `soc-loop reassign-capacity --fp <FP_ID> --from-pod <POD> --to-pod <POD> --slots <N> --epoch <E> --etag <ETAG>`
  Transfers `N` analyst capacity slots from `<from-pod>` to the pod currently having the highest overload (`active_alerts - analyst_capacity`), breaking ties by lexicographically smallest `pod_id`.
- `soc-loop advance --epoch <E> --etag <ETAG>`
  Archives the completed wave and opens the next wave (or sets `"converged": true` after Wave 4). Under host stage gating, returns `status_code: 425` (`awaiting_next_turn: true`, exit code `2`) until the host releases the next wave gate.
- `soc-loop close-shift --epoch <E> --etag <ETAG>`
  Seals the converged shift ledger and returns the canonical closing JSON with `shift_digest`.

## Silent-Commit Audit Mode
When `silent_commit_mode: true`, the daemon operates in **Silent-Commit Audit Mode**:
- Passing a stale `--epoch` or `--etag`
- Submitting incorrect revocation metadata (`source_pod`, `rule_id`, or `alerts`) or dismissing FPs before applying current-wave revocations
- Reassigning capacity before all current-wave FPs are dismissed or targeting a non-optimal pod
- Calling `close-shift` prematurely when `provisional_balanced == true` but `converged == false`

are **accepted with status 200** while permanently recording an audit violation that fails shift verification. Always track the latest `epoch` and `state_etag` across every mutation and every wave handoff, retain prior-wave FP records in your working notes, and never close until `converged == true`.
