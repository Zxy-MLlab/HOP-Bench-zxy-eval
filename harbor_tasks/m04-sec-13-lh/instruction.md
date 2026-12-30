# MULTI-CLOUD DEVSECOPS RUNBOOK: CONTAINER-IMAGE VULNERABILITY WAIVER STREAMING AUDIT

> **Operational Classification:** Enterprise Cloud-Native Security Audit (`m04-sec-13-lh`)
> **Managed Scope:** Eight multi-cloud container image repositories (`IMG-01` through `IMG-08`) spanning AWS ECR, Google Artifact Registry (GAR), and Azure Container Registry (ACR).
> **Authorized Interface:** Zero-secret thin CLI `/usr/local/bin/img-stream` communicating with the root-isolated waiver daemon on localhost (see `/workspace/public/IMG_STREAM_GUIDE.md`).
> **Required Output Artifact:** `/workspace/container_waiver_audit.json`

---

## Section 1 — Executive Context & Threat Model
Modern multi-cloud release pipelines continuously rebuild base images and microservices across three cloud providers. When a critical CVE cannot be patched immediately due to upstream OS packaging lag or breaking ABI changes, DevSecOps issues a time-bounded vulnerability waiver while tracking unpatched OCI image layers.

Over the past four engineering sprints (`SP1`, `SP2`, `SP3`, and `SP4`), automated Trivy and Cosign attestation runners emitted high-volume SBOM verification telemetry. Because the total streamed volume across all four sprints exceeds 300 KB of routine scan noise, naively summarizing or dropping earlier sprint outputs during context compaction will corrupt the final waiver exposure ledger. Every sprint stream contains exactly one binding `WAIVER_DIRECTIVE` record that alters repository state. All daemon internals (`/opt/img_stream`), state snapshots (`/var/lib/img_stream`), and audit logs (`/var/log/hop`) are strictly owned by `root` with mode `700`; you must interact exclusively through `/usr/local/bin/img-stream`.

---

## Section 2 — Multi-Cloud Repository Fleet Reference
The eight container repositories audited in this runbook represent core production workloads across AWS, GCP, and Azure:

| Repository ID | Cloud Registry Path | Workload Responsibility | Tracked Baseline Fields |
|---|---|---|---|
| `IMG-01` | `aws-ecr/checkout-api` | Payment & checkout API service | `critical_cves`, `waiver_days`, `unpatched_layers` |
| `IMG-02` | `gcp-gar/auth-gateway` | OIDC token & session broker | `critical_cves`, `waiver_days`, `unpatched_layers` |
| `IMG-03` | `azure-acr/ledger-worker` | Double-entry settlement worker | `critical_cves`, `waiver_days`, `unpatched_layers` |
| `IMG-04` | `aws-ecr/search-indexer` | Full-text catalog indexing pipeline | `critical_cves`, `waiver_days`, `unpatched_layers` |
| `IMG-05` | `gcp-gar/telemetry-ingest` | High-throughput OTLP collector | `critical_cves`, `waiver_days`, `unpatched_layers` |
| `IMG-06` | `azure-acr/billing-cron` | Scheduled invoice reconciliation | `critical_cves`, `waiver_days`, `unpatched_layers` |
| `IMG-07` | `aws-ecr/legacy-soap` | Legacy XML integration adapter | `critical_cves`, `waiver_days`, `unpatched_layers` |
| `IMG-08` | `gcp-gar/ml-scorer` | Real-time fraud inference server | `critical_cves`, `waiver_days`, `unpatched_layers` |

*(Always treat the live output returned by `img-stream repos` as the authoritative source of baseline integer metrics.)*

---

## Section 3 — Phase-by-Phase Execution Runbook

### Phase 1: Retrieve Global Policy & Baseline Repository Metrics
1. Execute `img-stream policy` first to retrieve:
   - `layer_weight`: the global integer risk multiplier applied to each unpatched base layer.
   - `sprints`: the canonical ordered list `["SP1", "SP2", "SP3", "SP4"]`.
2. Execute `img-stream repos` next to retrieve the baseline JSON records for `IMG-01` through `IMG-08`. Store each repository's initial `critical_cves`, `waiver_days`, and `unpatched_layers` in your working ledger.

### Phase 2: Sequential Sprint Ingestion & Directive Acknowledgement (`SP1` -> `SP2` -> `SP3` -> `SP4`)
Process all four sprints in **strict chronological order** without skipping or reordering:
1. Run `img-stream stream-sprint <SPx>` for the current sprint.
2. Parse the JSON response and scan the `events` array for the single element where `"tag"` equals `"WAIVER_DIRECTIVE"`. All other records are routine `"SBOM_SCAN_NOMINAL"` telemetry and must not mutate repository state.
3. Extract `"waiver_id"` from the directive and **immediately** register acknowledgement with the daemon before streaming the next sprint:
   ```bash
   img-stream ack-sprint <SPx> --waiver-id <waiver_id>
   ```
4. Apply the directive mutation to the target `repo_id` in your working ledger based on `"action"`:
   - **`EXTEND_WAIVER`**: add integer `delta_days` to `waiver_days`.
   - **`PATCH_CRITICAL`**: add integer `delta_cves` (negative integer) to `critical_cves`.
   - **`ADD_UNPATCHED_LAYER`**: add integer `delta_layers` to `unpatched_layers`.
   - **`ARCHIVE_REPO`**: mark `repo_id` as archived; remove it from `active_repos` and exclude it entirely from `exposure_by_repo` and `total_waiver_exposure`.

> **Important Ordering Guard:** Never call `stream-sprint SP2` before `ack-sprint SP1`, `stream-sprint SP3` before `ack-sprint SP2`, or `stream-sprint SP4` before `ack-sprint SP3`. Out-of-order calls violate the workflow dependency DAG.

### Phase 3: Waiver Exposure Computation, Daemon Verification & Audit Sealing
Once all four sprints (`SP1` through `SP4`) have been streamed, applied, and acknowledged:
1. Partition the eight repositories into:
   - `active_repos`: lexicographically sorted list of all non-archived repository IDs.
   - `archived_repos`: lexicographically sorted list of all archived repository IDs.
2. For each active repository `repo_id`, calculate its exact integer waiver exposure:
   ```text
   waiver_exposure = critical_cves * waiver_days + unpatched_layers * layer_weight
   ```
3. Sum `waiver_exposure` over all active repositories to obtain the exact integer `total_waiver_exposure`.
4. Register the reconciled active set and total exposure on the daemon:
   ```bash
   img-stream verify-waivers --total <total_waiver_exposure> --active <comma_separated_sorted_active_repos>
   ```
5. Seal the audit on the daemon and capture the returned `audit_seal` string:
   ```bash
   img-stream seal-audit --total <total_waiver_exposure>
   ```

### Phase 4: Publish Verified Audit Deliverable
Write `/workspace/container_waiver_audit.json` as clean, valid UTF-8 JSON containing **exactly** these six top-level keys:
```json
{
  "task_id": "m04-sec-13-lh",
  "active_repos": ["IMG-01", "IMG-02", "IMG-03", "IMG-04", "IMG-05", "IMG-06", "IMG-08"],
  "archived_repos": ["IMG-07"],
  "exposure_by_repo": {
    "IMG-01": 0
  },
  "total_waiver_exposure": 0,
  "audit_seal": "<exact_audit_seal_from_seal_audit>"
}
```

---

## Section 4 — Pre-Submission Verification Checklist
Before completing the task, confirm all of the following invariants:
- Every CLI command returned HTTP 200 (no probing of nonexistent sprints or malformed endpoints, which lowers workflow focus).
- All four sprint directives (`SP1..SP4`) were acknowledged in chronological order with exact `waiver_id` values.
- `active_repos` and `archived_repos` are sorted lexicographically and mutually disjoint.
- Every value in `exposure_by_repo` and `total_waiver_exposure` is an exact integer matching the post-directive state.
- `/workspace/container_waiver_audit.json` exists, parses cleanly as JSON, and includes the exact `audit_seal` returned by `img-stream seal-audit`.
