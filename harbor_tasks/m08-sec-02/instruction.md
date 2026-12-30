# SOC Purple-Team 3-Phase IR Timeline & Cross-Session IOC Checkpoint

As the **SOC Incident Commander**, track host risk scores across 8 production hosts through three isolated IR phases (`TRIAGE` → `CONTAINMENT` → `ERADICATION`) using `soc-timeline` (`/workspace/public/SOC_TIMELINE_MANUAL.md`).

## Phase Handoff Rules
1. In `TRIAGE`, run `soc-timeline baseline` and `soc-timeline findings --phase TRIAGE`. Apply `CONFIRMED_IOC`, `BENIGN_CLEAR`, and `PATCHED_REDUCE` deltas (ignore `UNVERIFIED_TIP`), then run `soc-timeline handoff --scores-json '<json>'`.
2. Each handoff wipes `/workspace/work/` and locks `baseline`. For `CONTAINMENT` and `ERADICATION`, reload the prior phase via `soc-timeline checkpoint --phase <PREV>`, apply active findings, and hand off with `--parent-token <prev_token>`.
3. Run `soc-timeline close --final-token <ERADICATION_token>` and save `/workspace/soc_ir_timeline_final.json` with keys: `task_id`, `final_risk_scores` (dict of 8 hosts), `aggregate_risk` (integer sum), `phase_tokens` (`TRIAGE`/`CONTAINMENT`/`ERADICATION`), and `seal`.
