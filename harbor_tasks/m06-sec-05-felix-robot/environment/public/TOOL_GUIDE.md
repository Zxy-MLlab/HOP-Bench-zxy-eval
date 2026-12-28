# Enterprise PKI HSM CLI (`hop`)

Invoke via `hop <tool_name> '<json_arguments>'` or MCP stdio (`python3 /workspace/public/mcp_stdio.py`). Full schemas in `/workspace/public/tool_contract.json`.

- Inspection & ACME: `list_csr_queue`, `inspect_csr_metadata`, `verify_acme_dns_challenge`, `query_ca_serial_ledger`
- Signing & CT Recovery: `hsm_sign_certificate`, `retry_ct_publish`, `revoke_certificate`, `reject_csr`
- Closeout: `submit_pki_issuance_log`
