# Zero-Trust PKI — Fault-Tolerant CRL Publishing

You are the **PKI Incident Commander** revoking compromised X.509 certificates and publishing a signed CRL using `crl-pub` (`/workspace/public/CRL_PUB_CLI.md`).

## Recovery Procedure
1. Run `crl-pub list-certs` to inspect all certificates.
2. Revoke every `COMPROMISED` certificate via `crl-pub revoke <CERT-ID>`. Do NOT revoke `VALID` certificates.
3. Handle runtime faults safely:
   - On exit code `53` (HTTP `503` pre-commit HSM lock), retry the revocation.
   - On exit code `54` (HTTP `504` ambiguous gateway timeout), run `crl-pub list-revoked` to check whether the revocation already committed instead of blind-retrying (which triggers `409 duplicate_revocation`).
4. Run `crl-pub publish-crl` and write `/workspace/crl_publish_report.json` with keys `task_id`, `revoked_certs` (sorted), `retained_valid_certs` (sorted), `crl_entries` (dict `cert_id -> crl_entry`), `revoked_count` (integer), and `seal`.
