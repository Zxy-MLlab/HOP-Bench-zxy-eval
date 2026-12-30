# Clinical Suppression API Guide
Base URL: `http://127.0.0.1:8829` | Quota: **55 HTTP calls**
- `GET /api/stage/1` / `2` / `3` — Stage matrix or cumulative `deltas` (`2` & `3` require `X-Session-Token` and `X-Prior-Digest`). Permanently `410 Gone` after rollover.
- `GET /api/stage/{1|2|3}/feed?page=<0..2>` — Paginated clinical audit & governance feed for the open stage (same auth headers; `410 Gone` after rollover).
- `POST /api/session/rollover` — Closes current stage; returns one-time `handoff_digest` and `next_session_token`.
- `POST /api/finalize` — Stage 4 (requires `X-Session-Token` and `X-Prior-Digest`); returns `seal`.
