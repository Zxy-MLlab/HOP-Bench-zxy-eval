# CVE-2026-41892 3-Ring Fleet Patch Rollout

Operate the patch controller at `http://127.0.0.1:8987` across 8 clusters (`CLU-USW1`..`CLU-AFW1`). See `/workspace/public/PATCH_RING_RUNBOOK.md` for full rules and schema.

- **CANARY**: `GET /api/patch/opening`, `GET /api/patch/ring/CANARY/directives`, compute ring state, `POST /api/patch/handoff` (`parent_digest = genesis_digest`). Handoffs wipe `/workspace/work/` and lock `/opening` (`410`).
- **REGIONAL / GLOBAL**: Reload `GET /api/patch/checkpoint/<PREV>`, fetch active ring directives, update all 8 clusters, and chain `POST /api/patch/handoff`.
- **Finalize**: Reload `GET /api/patch/checkpoint/GLOBAL`, call `POST /api/patch/finalize`, and save `/workspace/patch_rollout_summary.json`.
