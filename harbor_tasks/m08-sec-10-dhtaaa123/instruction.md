# Multi-Shift Security Isolation Register & Cross-Session Rollback Recovery

You are completing a 3-shift isolation review across 10 cases (`CASE-01`..`CASE-10`) on `http://127.0.0.1:8830` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Policy & Session Boundaries
- **Hard Shift Resets**: Once Shift 1 closes (`/api/shift1/end`), both `/api/shift1/intake` and all `/api/shift1/log` pages permanently return `410 Gone`. Once Shift 2 closes (`/api/shift2/end`), all `/api/shift2/deltas/*` and `/api/shift2/bulletin` pages permanently return `410 Gone`.
- **Shift Logs & Bulletins**: Inspect all Shift-1 audit log pages (`/api/shift1/log?page=0..3`) and Shift-2 bulletin pages (`/api/shift2/bulletin?page=0..1`) before closing each shift; they contain active freezes, rescissions, capacity policies, and audit verification codes required in Shift 3.
- **Delta Revision, Rollback & Dependency Cascade**: Within each case, if multiple Shift-2 deltas share the same `seq`, only the highest `rev` supersedes earlier revisions. In Shift 3, apply all non-reverted surviving commits in ascending integer `seq` order on top of the Shift-1 baseline, honor active freezes/overrides, enforce parent→child `depends_on` cascades (a child is active only if both itself and its parent are `"ALLOW"`), and apply any active tenant capacity policy.
- Finalize via `POST /api/shift3/finalize` and write `/workspace/isolation_register.json` with keys `cases` (mapping each case ID to `{"tenant", "active", "bytes", "effective_commits"}`), `reverted` (sorted), `throttled_items` (sorted), `shift1_audit_code`, and `seal`.

> **Gateway Session Quota**: 70 HTTP API calls (`X-Shift-Calls-Remaining`).
