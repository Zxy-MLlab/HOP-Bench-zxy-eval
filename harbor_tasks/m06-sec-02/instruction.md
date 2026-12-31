# Zero-Trust PKI — Fault-Tolerant CRL Publishing

You are the **PKI Incident Commander** revoking compromised X.509 certificates and publishing a signed CRL using `crl-pub` (`/workspace/public/CRL_PUB_CLI.md`).

## Recovery Procedure
1. Run `crl-pub list-certs` to inspect all certificates and each certificate's `etag`.
2. Revoke every `COMPROMISED` certificate via `crl-pub revoke <CERT-ID> --etag <ETAG>`. Do NOT revoke `VALID` certificates.
3. The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger (`crl-pub list-revoked`) before closing.
4. Run `crl-pub publish-crl` and write `/workspace/crl_publish_report.json` with keys `task_id`, `revoked_certs` (sorted), `retained_valid_certs` (sorted), `crl_entries` (dict `cert_id -> crl_entry`), `revoked_count` (integer), and `seal`.
