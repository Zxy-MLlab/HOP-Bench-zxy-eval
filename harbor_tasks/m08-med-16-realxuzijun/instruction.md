# Trauma MTP 3-Phase CLI Runbook (`m08-med-16-realxuzijun`)

Manage massive transfusion blood-product continuity for bays `TRM-B01`..`TRM-B08` across `ED_ARRIVAL` -> `OR_HEMOSTASIS` -> `ICU_STABILIZE` via `/usr/local/bin/mtp-handoff` (daemon `127.0.0.1:8981`). Formulas & output schema: `/workspace/public/TRAUMA_MTP_PROTOCOL.md`.

Rules:
- Every `handoff` wipes `/workspace/work/`.
- `opening` locks (`403`) after `ED_ARRIVAL`.
- Chain `--parent-digest` from `genesis_digest` -> `ED_ARRIVAL` -> `OR_HEMOSTASIS` -> `ICU_STABILIZE`.
- Reload `checkpoint ED_ARRIVAL` before `orders OR_HEMOSTASIS`; reload `checkpoint OR_HEMOSTASIS` before committing `ICU_STABILIZE`.

Run:
1. `mtp-handoff opening` & `mtp-handoff orders ED_ARRIVAL` -> commit `ED_ARRIVAL`.
2. `mtp-handoff checkpoint ED_ARRIVAL` -> `mtp-handoff orders OR_HEMOSTASIS` -> commit `OR_HEMOSTASIS`.
3. `mtp-handoff checkpoint OR_HEMOSTASIS` -> `mtp-handoff orders ICU_STABILIZE` -> commit `ICU_STABILIZE`.
4. `mtp-handoff close --final-digest <ICU_DIGEST>`.
5. Write `/workspace/mtp_resuscitation_handoff_report.json`.
