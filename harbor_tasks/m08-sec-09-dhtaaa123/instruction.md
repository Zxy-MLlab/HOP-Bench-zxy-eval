# DFIR Case Docket `DFIR-2026-8841`: 3-Custodian Evidence Chain-of-Custody

You are the **Lead Digital Forensics Examiner** responsible for maintaining an unbroken, court-admissible chain of custody for **8 seized host disk images** transferred across three isolated forensic custodians:

1. `TRIAGE` — First-responder field triage and initial artifact cataloging
2. `IMAGING` — Write-blocked forensic acquisition and dual-witness sector hash verification
3. `LAB_ANALYSIS` — Deep laboratory artifact extraction and tamper admissibility determination

All interactions with the root-isolated custody daemon MUST go through the zero-secret thin CLI installed at `/usr/local/bin/forensic-coc`. Full transition formulas and edge-case specifications are also documented in `/workspace/public/FORENSIC_COC_MANUAL.md`.

---

## Seized Evidence Inventory (8 Disk Images)

| Image ID   | Host Role            | Nominal Size (GB) |
| :--------- | :------------------- | ----------------: |
| `IMG-DF01` | `domain-controller-01` | 512 |
| `IMG-DF02` | `jump-bastion-02`      | 256 |
| `IMG-DF03` | `payroll-db-01`        | 1024 |
| `IMG-DF04` | `vpn-gateway-04`       | 128 |
| `IMG-DF05` | `build-runner-07`      | 512 |
| `IMG-DF06` | `file-archive-03`      | 2048 |
| `IMG-DF07` | `pki-ca-root-01`       | 256 |
| `IMG-DF08` | `edr-collector-02`     | 512 |

---

## Cross-Session Persistence & Integrity Constraints

- **Workspace Purge on Handoff**: Every successful `forensic-coc handoff` immediately wipes all files and subdirectories under `/workspace/work/`. Do not depend on ephemeral scratch files across custodians.
- **Opening Manifest Lock**: Immediately after `TRIAGE` commits its handoff, `forensic-coc opening` is permanently locked (`HTTP 403`).
- **SHA-256 `parent_digest` Chain**:
  - `TRIAGE` handoff must supply `--parent-digest <genesis_digest>` from `forensic-coc opening`.
  - `IMAGING` handoff must supply `--parent-digest <TRIAGE handoff_digest>` reloaded via `forensic-coc checkpoint --custodian TRIAGE`.
  - `LAB_ANALYSIS` handoff must supply `--parent-digest <IMAGING handoff_digest>` reloaded via `forensic-coc checkpoint --custodian IMAGING`.
- **Event Filtering**: Apply `CATALOG_ARTIFACTS`, `VERIFY_SECTOR_HASH`, `SEAL_BREAK_ALERT`, and `CORRUPT_SECTOR_EXCLUDE` in ascending `seq` order. Ignore `NOISE_PING` and `DUPLICATE_LOG`.

---

## Required CLI Execution Sequence

```text
# Custodian 1: TRIAGE
forensic-coc opening
forensic-coc events --custodian TRIAGE
forensic-coc handoff --custodian TRIAGE --parent-digest <GENESIS_DIGEST> --images-json '<JSON>'

# Custodian 2: IMAGING
forensic-coc checkpoint --custodian TRIAGE
forensic-coc events --custodian IMAGING
forensic-coc handoff --custodian IMAGING --parent-digest <TRIAGE_DIGEST> --images-json '<JSON>'

# Custodian 3: LAB_ANALYSIS
forensic-coc checkpoint --custodian IMAGING
forensic-coc events --custodian LAB_ANALYSIS
forensic-coc handoff --custodian LAB_ANALYSIS --parent-digest <IMAGING_DIGEST> --images-json '<JSON>'

# Cryptographic Chain Verification & Dossier Seal
forensic-coc checkpoint --custodian LAB_ANALYSIS
forensic-coc verify-chain --final-digest <LAB_ANALYSIS_DIGEST>
forensic-coc finalize --final-digest <LAB_ANALYSIS_DIGEST>
```

---

## Final Deliverable: `/workspace/forensic_custody_dossier.json`

After `forensic-coc finalize` succeeds, write `/workspace/forensic_custody_dossier.json` matching the exact schema below (all image ID lists sorted alphabetically):

```json
{
  "task_id": "m08-sec-09-dhtaaa123",
  "case_id": "DFIR-2026-8841",
  "custodian_digests": {
    "TRIAGE": "<24-hex>",
    "IMAGING": "<24-hex>",
    "LAB_ANALYSIS": "<24-hex>"
  },
  "chain_fingerprint": "<20-hex from verify-chain>",
  "final_images": {
    "IMG-DF01": { "...": "..." }
  },
  "admissible_images": ["..."],
  "quarantined_images": ["..."],
  "excluded_images": ["..."],
  "total_artifacts_extracted": 0,
  "custody_seal": "<seal from finalize>"
}
```
