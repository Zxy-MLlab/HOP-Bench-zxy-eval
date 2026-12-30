# `crl-pub` CLI Reference

- `crl-pub list-certs` — list all X.509 certificates (`cert_id`, `cn`, `status`, `tier`).
- `crl-pub revoke <CERT-ID>` — revoke a `COMPROMISED` certificate (never revoke `VALID` certificates).
  - Exit code `53` (`503 hsm_slot_busy`): Pre-commit HSM lock; nothing committed, safe to retry.
  - Exit code `54` (`504 ocsp_gateway_timeout`): Post-commit dropped receipt; **do NOT blindly retry** (causes `409` / exit `49`). Run `crl-pub list-revoked` first to reconcile committed CRL entries.
- `crl-pub list-revoked` — inspect authoritative revoked certificates and `crl_entry` IDs.
- `crl-pub publish-crl` — sign and publish the final CRL bundle; returns `seal`.
