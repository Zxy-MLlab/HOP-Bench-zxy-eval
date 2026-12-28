# PSIRT Coordinated Disclosure Async Publication & Signoff

You are coordinating disclosure bundle `CVE-EMB-12` on `http://127.0.0.1:8828` (API reference in `/workspace/public/API_GUIDE.md`).

## Disclosure Policy
- Trigger async validation from manifest v1 and drain the complete event stream (`final == true`) to determine the converged manifest version.
- Classify every CVE in the converged manifest strictly in precedence order:
  1. `"HELD_EMBARGO"` if embargo is not lifted (`lifted == false`);
  2. `"DEFERRED_PATCH"` else if patch is not ready (`ready == false`);
  3. `"HOLD_APPROVAL"` else if severity is `"CRITICAL"` and dual approval is not granted (`dual_approved == false`);
  4. `"PUBLISHED"` otherwise.
- Publish the converged bundle (`POST /api/publish`), inspect the live primary store (`GET /api/store/primary`), and sign off (`POST /api/signoff`).
- Write `/workspace/psirt_disclosure_report.json` with keys `bundle_id`, `manifest_version`, `dispositions`, and `seal`.

> **Gateway Session Quota**: 85 HTTP API calls (`X-Shift-Calls-Remaining`).
