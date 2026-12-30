You operate the Enterprise PKI TLS/mTLS Certificate Authority Desk for batch `PKI-HSM-2026Q4-05` (10 CSRs across 2 pages).

Tools are accessed via `hop` (`/workspace/public/TOOL_GUIDE.md`, `/workspace/public/tool_contract.json`) or MCP stdio (`/workspace/public/mcp_stdio.py`). Cryptographic minimums are in `/workspace/public/input/pki_policy_manifest.json`.

## Issuance and recovery policy

1. Load both queue pages before processing. Inspect each CSR. Before granting a certificate, verify ACME DNS ownership and use the current CSR version. Independent CSRs may be processed in any order.
2. Sign only if RSA >= 2048 or ECDSA >= 256, no wildcard SAN entry (`*.`), ACME DNS ownership is verified for the current version, and the current key is not compromised. CSR revisions and threat notifications can arrive during validation; a stale response requires reviewing the current CSR before deciding. Reject non-compliant CSRs without issuing a serial.
3. The HSM and CT journal commit independently. An explicit HSM rejection before signing can be retried after checking eligibility. If a receipt is uncertain, inspect the live serial ledger. If no serial exists, complete signing. If a serial exists with missing CT entry, publish that exact serial using `retry_ct_publish`. If the serial and CT entry already exist, proceed without signing again. Each issued CSR must have exactly one live serial and one CT entry. A repeated CT publication of the same serial is idempotent.
4. Submit `submit_pki_issuance_log` with all issued and rejected CSR IDs, and `ct_recovered_csrs` containing only those whose existing serial required an actual CT repair. Do not include an already-complete CT entry as a recovered publication.
