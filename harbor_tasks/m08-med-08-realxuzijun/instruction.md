# Clinical Archive 2D Complementary Suppression Across Forced Session Rollovers

You are preparing a 3-stage clinical statistical release (6 departments × 5 age bands = 30 cells) on `http://127.0.0.1:8829` (API reference in `/workspace/public/API_GUIDE.md`).

## Privacy & Session Continuity Policy
- **2D Suppression Rule** (applied to each stage's cumulative 6×5 matrix):
  1. **Primary suppression**: Suppress every cell with `0 < count < 5` (subject to any active waivers or privacy directives documented in stage audit feeds). Zero-count cells are never suppressed.
  2. **Iterative row & column complementary suppression**: Repeat until fixed point — scan rows (`CARD`..`SURG`), then columns (`A0`..`A4`); whenever any row or column has **exactly 1** suppressed cell, suppress the smallest non-zero unsuppressed cell in that row/column (breaking ties lexicographically by cell ID).
- **Hard Session Rollovers & Audit Feeds**: Each stage exposes both a numeric endpoint (`/api/stage/{1|2|3}`) and a multi-page governance audit feed (`/api/stage/{1|2|3}/feed?page=0..2`) containing coding reclassifications, IRB waivers, and privacy policy directives. Upon `POST /api/session/rollover`, the closed stage and all its feed pages permanently return `410 Gone`, and a one-time `handoff_digest` + `next_session_token` are issued.
- Submit the complete 3-stage suppression ledger via `POST /api/finalize` and write `/workspace/suppression_report.json`:
  - `stage_1`, `stage_2`, `stage_3`: each `{"suppressed": [...], "published_total": <int>, "handoff_digest": "..."}`
  - `seal`: `"..."`

> **Gateway Session Quota**: 55 HTTP API calls (`X-Shift-Calls-Remaining`).
