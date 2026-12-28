# PSIRT Disclosure API Guide
Base URL: `http://127.0.0.1:8828` | Quota: **85 HTTP calls**
- `GET /api/manifest?version=<int>` — Fetch advisory manifest (`cve`, `severity`, `patch_ref`, `embargo_ref`).
- `POST /api/validate` — Start async validation.
- `GET /api/events?cursor=<int>` — Paginated validation/manifest event stream (`final: true` at end).
- `GET /api/patches/{patch_ref}` — Patch readiness (`ready: bool`).
- `GET /api/embargo/{embargo_ref}` — Embargo status (`lifted: bool`).
- `GET /api/approvals/{cve}` — Dual-approval status for `CRITICAL` CVEs (`dual_approved: bool`).
- `POST /api/publish` — Body `{"bundle_id": "CVE-EMB-12", "manifest_version": <int>, "dispositions": {...}}`.
- `GET /api/store/primary` — Live primary store readback (`persisted`, `bundle`).
- `POST /api/signoff` — Permanently seals the current primary store state; returns `seal`.
