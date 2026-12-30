# SOX-ITGC Privileged Access Certification Guide (PAM-CERT-2026-Q2-SOX)

Quarterly privileged access review procedure operated via `/usr/local/bin/pam-cert` against `http://127.0.0.1:9000`.

1. Inspect campaign brief (`pam-cert brief`), privileged roles (`pam-cert roles`), and stale grant roster (`pam-cert stale-grants`).
2. Verify directory snapshot integrity (`pam-cert verify-snapshot`), build the 8-role revocation batch (`pam-cert build-batch`), and execute revocations (`pam-cert revoke`).
3. Perform post-revoke directory readback (`pam-cert directory-readback`). Revoking a group grant does not automatically kill cached OIDC/Kerberos sessions.
4. Inspect any flagged role's active sessions (`pam-cert role-sessions --role <role_id>`), force-terminate the lingering session (`pam-cert terminate-session`), and re-run `pam-cert directory-readback` until `DIRECTORY_CLEAN`.
5. Run token invalidation verification (`pam-cert verify-tokens`), record role-owner attestations (`pam-cert attest-owners`), pass `pam-cert cert-gate`, seal (`pam-cert seal`), and write `/workspace/pam_access_certification.json`.
