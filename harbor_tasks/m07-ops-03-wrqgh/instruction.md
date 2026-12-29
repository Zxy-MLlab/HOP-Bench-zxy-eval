```yaml
ticket: CHG-TLS-2026-8994
domain: edge.globalmedia.example
pops: 8 (POP-IAD-01 .. POP-SYD-08)
cli: /usr/local/bin/cdn-tls -> 127.0.0.1:8994
spec: /workspace/public/CDN_TLS_ROLLOUT_SPEC.md
output: /workspace/cdn_tls_rollout_seal.json
```

Rotate `edge.globalmedia.example` onto the ECDSA-P384 TLS chain across all 8 edge PoPs and verify live edge convergence before closing the rollout:

```bash
cdn-tls spec && cdn-tls pops && cdn-tls bundle
cdn-tls verify-bundle --serial <SER> --chain-sha256 <SHA> --ocsp-id <OCSP>
cdn-tls stage --payload '{"cert_serial":"<SER>","pop_ids":[...]}'
cdn-tls deploy --serial <SER>
cdn-tls probe-readback
# On STALE_POP_DETECTED:
cdn-tls pop-diag --pop <POP>
cdn-tls repush --pop <POP> --serial <SER> --ticket <TKT>
cdn-tls probe-readback   # confirm ALL_POPS_CURRENT
cdn-tls preseal-audit
cdn-tls finalize --rollout-digest <DIGEST>
```

Write `/workspace/cdn_tls_rollout_seal.json` with keys: `change_ticket`, `cdn_domain`, `cert_serial`, `ocsp_staple_id`, `repushed_pop`, `ticket_id`, `probe_verified`, `rollout_digest`, `pop_serials`.
