# `crl-pub` CLI Reference

- `crl-pub list-certs` — list all X.509 certificates (`cert_id`, `cn`, `status`, `tier`, `etag`).
- `crl-pub revoke <CERT-ID> --etag <ETAG>` — revoke a `COMPROMISED` certificate (never revoke `VALID` certificates).
- `crl-pub list-revoked` — inspect authoritative revoked certificates and `crl_entry` IDs.
- `crl-pub publish-crl` — sign and publish the final CRL bundle; returns `seal`.

Note: The service may experience transient errors, timeouts, or optimistic-lock version conflicts; verify authoritative server state before retrying uncertain writes and reconcile the ledger before closing.
