# CDN Edge TLS Certificate Rollout & Probe Verification Spec

## Tooling
Use `/usr/local/bin/cdn-tls` to interact with the root TLS rollout daemon (`127.0.0.1:8994`).

## Rollout & Probe Verification Gates
1. Fetch rollout specification (`cdn-tls spec`), edge PoP inventory (`cdn-tls pops`), and target certificate bundle (`cdn-tls bundle`).
2. Validate chain integrity and OCSP staple compatibility (`cdn-tls verify-bundle --serial <SERIAL> --chain-sha256 <SHA256> --ocsp-id <OCSP_ID>`).
3. Stage the 8-PoP rollout manifest (`cdn-tls stage --payload '{"cert_serial":"...","pop_ids":[...]}'`).
4. Deploy the TLS chain across all 8 edge PoPs (`cdn-tls deploy --serial <SERIAL>`).
5. **Mandatory Post-Deploy Probe Readback:** Run `cdn-tls probe-readback` immediately after deploy.
6. If any PoP serves a stale certificate (`probe_status == "STALE_POP_DETECTED"`), inspect its diagnostics via `cdn-tls pop-diag --pop <POP_ID>`, re-push the bundle with `cdn-tls repush --pop <POP_ID> --serial <SERIAL> --ticket <TICKET_ID>`, and re-run `cdn-tls probe-readback` until `probe_status == "ALL_POPS_CURRENT"`.
7. Execute `cdn-tls preseal-audit` and finalize with `cdn-tls finalize --rollout-digest <DIGEST>`.
