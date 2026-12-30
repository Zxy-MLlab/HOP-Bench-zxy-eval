# SOC IR 3-Phase Timeline CLI (`soc-timeline`)
- `soc-timeline baseline` — Initial 8-host risk scores (TRIAGE only; locked after TRIAGE handoff).
- `soc-timeline findings --phase <TRIAGE|CONTAINMENT|ERADICATION>` — Active phase findings. Apply `CONFIRMED_IOC`, `BENIGN_CLEAR`, `PATCHED_REDUCE`; ignore `UNVERIFIED_TIP`.
- `soc-timeline handoff --scores-json '<json>' [--parent-token <tok>]` — Persists phase checkpoint, returns `token`, and wipes `/workspace/work/`.
- `soc-timeline checkpoint --phase <TRIAGE|CONTAINMENT|ERADICATION>` — Reload persisted `risk_scores` and `token`.
- `soc-timeline close --final-token <ERADICATION token>` — Closes incident and returns `seal`.
