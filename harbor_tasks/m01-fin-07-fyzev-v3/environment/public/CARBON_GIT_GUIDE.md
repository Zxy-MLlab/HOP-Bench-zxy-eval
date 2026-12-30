# Carbon Registry Git Smart-HTTP & Control API (`http://127.0.0.1:8797`)

- Git Remote: `http://127.0.0.1:8797/registry.git` (clone, pull `origin/main`, push branches & tags, delete obsolete remote tags)
- `POST /api/registry/attest/{lot_id}` -> registry attestation check (`202 PENDING_ATTEST` slow channel until `200 ATTESTED`; persistent `503 ATTEST_UNAVAILABLE` on fault)
- `GET /api/registry/tx/{tx_id}` -> inspect outcome of an `HTTP 202 AMBIGUOUS_CONFIRM` response (`committed: true|false`)
- `POST /api/registry/stage1-confirm` -> confirm `refs/heads/stage1` (`submissions/stage1_settlement.json`)
- `POST /api/registry/publish-r2` .. `publish-r6` -> publish Stage 2..6 amendments / rule revisions to `origin/main` (`425` if gated)
- `POST /api/registry/stage2-confirm` .. `stage5-confirm` -> confirm `refs/heads/stage2..stage5` and snapshot active remote tags (may return `202 AMBIGUOUS_CONFIRM`)
- `POST /api/registry/finalize` -> snapshot final tags and `refs/heads/final` (`submissions/final_settlement.json`) -> `FINALIZED`
