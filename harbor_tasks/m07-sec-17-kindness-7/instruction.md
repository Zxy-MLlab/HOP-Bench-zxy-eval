# SOX-ITGC Quarterly Privileged Access Certification Brief

Campaign `PAM-CERT-2026-Q2-SOX` (`SOX-ITGC-PAM-v3.4`) requires full stale-grant revocation and live directory verification across eight high-privilege enterprise roles. Operate the certification daemon (`http://127.0.0.1:9000`) solely through `/usr/local/bin/pam-cert` (reference guide: `/workspace/public/PAM_CERTIFICATION_GUIDE.md`).

## Background & Operational Requirement

In previous quarterly audits, removing stale group memberships from the identity directory did not immediately terminate cached OIDC or Kerberos elevated sessions. Therefore, this certification enforces a mandatory post-revocation directory readback gate. Every privileged role must be cleared of both stale grants and lingering active sessions before token invalidation, owner attestation, and final cryptographic sealing can proceed. Any attempt to bypass readback or invoke `cert-gate` / `seal` prematurely will be rejected with HTTP 409 and fail compliance verification.

## Step-by-Step Audit Procedure

1. Retrieve campaign metadata (`pam-cert brief`), the eight-role directory roster (`pam-cert roles`), and the stale-grant breakdown (`pam-cert stale-grants`).
2. Validate snapshot integrity with `pam-cert verify-snapshot --campaign <id> --baseline <base> --snapshot-sha256 <sha>`.
3. Construct the eight-role revocation batch via `pam-cert build-batch --payload '{"campaign_id":"...","role_ids":[...]}'` and run `pam-cert revoke --campaign <id>`.
4. Execute `pam-cert directory-readback`. When `LINGERING_SESSION_FOUND` is returned, inspect the flagged role using `pam-cert role-sessions --role <role_id>` to extract `session_id` and `kill_auth_code`, then force-clear it with `pam-cert terminate-session --role <role_id> --session <sid> --auth-code <code>`.
5. Re-run `pam-cert directory-readback` and confirm `directory_status` equals `DIRECTORY_CLEAN`.
6. Complete post-cleanup controls: `pam-cert verify-tokens --campaign <id>` followed by `pam-cert attest-owners --campaign <id>`.
7. Evaluate `pam-cert cert-gate` to compute `cert_digest`, then seal the campaign with `pam-cert seal --cert-digest <digest>`.

## Required Audit Artifact

Save `/workspace/pam_access_certification.json` containing `campaign_id`, `policy_baseline`, `directory_snapshot_sha256`, `cleared_role_id`, `terminated_session_id`, `kill_auth_code`, `directory_clean` (`true`), `tokens_invalidated` (`true`), `owners_attested` (`true`), `cert_digest`, and `role_revoked_counts` (mapping each of the eight `role_id` entries to its integer count of revoked stale grants). Avoid extraneous or off-task CLI invocations.
