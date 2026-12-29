# Enterprise SOC Triage CLI Playbook (`soc-loop`)

All interactions go through `/usr/local/bin/soc-loop`, which talks to the privileged SOC triage daemon on `127.0.0.1:9014`.

## Subcommands
- `soc-loop shift-info` — Displays `shift_id`, `current_wave`, `total_capacity` (110), `call_budget` (40), and convergence flags.
- `soc-loop pods` — Lists all 8 regional SOC pods with `analyst_capacity`, `active_alerts`, and `overload` (`active_alerts - analyst_capacity`).
- `soc-loop fp-queue` — Lists false-positive dismissal bulletins unlocked in the current triage wave.
- `soc-loop dismiss-fp --fp <FP_ID>` — Applies the FP dismissal to its source pod, lowering `active_alerts` and freeing analyst capacity.
- `soc-loop reassign-capacity --fp <FP_ID> --from-pod <POD> --to-pod <POD> --slots <N>` — Transfers `N` analyst capacity slots from `<from-pod>` to the highest-overload pod (alphabetical tie-break).
- `soc-loop advance` — Gates progression to the next triage wave once all current-wave FPs are reassigned. Sets `"converged": true` after Wave 3.
- `soc-loop verify-queue` — Confirms zero overloaded pods and `ready_to_close: true`.
- `soc-loop close-shift` — Seals the shift ledger and returns the canonical JSON summary with `shift_digest`.
