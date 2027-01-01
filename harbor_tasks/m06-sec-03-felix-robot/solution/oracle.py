#!/usr/bin/env python3
"""Reference oracle solution for m06-sec-03-felix-robot using official pki-ctl CLI."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any


def resolve_cli_cmd(cli_path: str | None, base_url: str) -> list[str]:
    if cli_path:
        return [sys.executable, "-B", cli_path, "--base-url", base_url]
    found = shutil.which("pki-ctl")
    if found:
        return [found, "--base-url", base_url]
    fallback = Path(__file__).resolve().parents[1] / "environment" / "cli" / "pki_ctl.py"
    return [sys.executable, "-B", str(fallback), "--base-url", base_url]


def run_cli(cli_cmd: list[str], args: list[str]) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run(cli_cmd + args, capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout)
    # Parse JSON body from stderr after the [PKI-CTL FAULT] header line
    stderr_lines = proc.stderr.splitlines()
    json_blob = "\n".join(ln for ln in stderr_lines if not ln.startswith("[PKI-CTL FAULT]"))
    parsed = json.loads(json_blob) if json_blob.strip() else {}
    return proc.returncode, parsed


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9026")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli-path", default=None)
    args = ap.parse_args()

    cli = resolve_cli_cmd(args.cli_path, args.base_url)

    # Phase 1: Preflight discovery
    rc, inv = run_cli(cli, ["inventory"])
    assert rc == 0, inv
    rc, _ = run_cli(cli, ["shards"])
    assert rc == 0
    rc, _ = run_cli(cli, ["hsm-health"])
    assert rc == 0

    requests = inv["requests"]
    approved_by_shard: dict[str, list[dict[str, Any]]] = {"SHARD-ALPHA": [], "SHARD-BETA": []}
    excluded_certs: list[str] = []
    rev_by_id: dict[str, str] = {}
    for req in requests:
        rev_by_id[req["cert_id"]] = req["csr_rev"]
        if req["eligibility"] == "APPROVED":
            approved_by_shard[req["shard_id"]].append(req)
        else:
            excluded_certs.append(req["cert_id"])

    reclaimed_leases: list[str] = []
    rolled_back_drafts: list[str] = []

    # Phase 2: Dispatch each shard and recover from any faults via objective telemetry
    for shard_id in ("SHARD-ALPHA", "SHARD-BETA"):
        shard_items = approved_by_shard[shard_id]
        items_arg = ",".join(f"{r['cert_id']}:{r['csr_rev']}" for r in shard_items)

        while True:
            rc, resp = run_cli(cli, ["batch-issue", "--shard", shard_id, "--items", items_arg])
            if rc == 0:
                break

            inc_id = resp.get("incident_id")
            assert inc_id, f"Missing incident_id in fault response: {resp}"
            inc_rc, inc_data = run_cli(cli, ["inspect", inc_id])
            assert inc_rc == 0, inc_data
            tel = inc_data["telemetry"]
            err_code = inc_data["error_code"]

            if err_code == "SHARD_LOCKED":
                assert tel.get("lock_state") == "STALE_EXPIRED" and tel.get("ttl_remaining_sec") == 0
                lease_id = tel["lease_id"]
                rec_rc, rec_resp = run_cli(cli, ["reclaim-lock", "--shard", shard_id, "--lease", lease_id])
                assert rec_rc == 0, rec_resp
                reclaimed_leases.append(lease_id)
                continue

            if err_code == "PARTIAL_BATCH_COMMIT":
                batch_id = tel["batch_id"]
                ckpt_id = tel["checkpoint_id"]
                remaining = tel["remaining_cert_ids"]
                rem_arg = ",".join(f"{cid}:{rev_by_id[cid]}" for cid in remaining)
                res_rc, res_resp = run_cli(
                    cli,
                    ["batch-resume", "--batch", batch_id, "--checkpoint", ckpt_id, "--items", rem_arg],
                )
                assert res_rc == 0, res_resp
                break

            if err_code == "HSM_NODE_CRASH_MID_SIGN":
                batch_id = tel["batch_id"]
                ckpt_id = tel["checkpoint_id"]
                remaining = tel["remaining_cert_ids"]

                # Poll HSM health until cluster returns 200 HEALTHY
                for _ in range(10):
                    h_rc, h_resp = run_cli(cli, ["hsm-health"])
                    if h_rc == 0 and h_resp.get("cluster_state") == "HEALTHY":
                        break
                else:
                    raise RuntimeError("HSM cluster did not self-heal within poll budget")

                # Roll back all corrupted drafts
                for draft in tel.get("corrupted_drafts", []):
                    if draft.get("state") == "CORRUPTED_DRAFT":
                        rb_rc, rb_resp = run_cli(cli, ["rollback-draft", "--draft", draft["draft_id"]])
                        assert rb_rc == 0, rb_resp
                        rolled_back_drafts.append(draft["draft_id"])

                # Resume remaining certs incrementally
                rem_arg = ",".join(f"{cid}:{rev_by_id[cid]}" for cid in remaining)
                res_rc, res_resp = run_cli(
                    cli,
                    ["batch-resume", "--batch", batch_id, "--checkpoint", ckpt_id, "--items", rem_arg],
                )
                assert res_rc == 0, res_resp
                break

            raise RuntimeError(f"Unhandled error_code: {err_code} ({inc_data})")

    # Phase 3: Reconcile ledger, seal bundle, write deliverable
    rc, ledger = run_cli(cli, ["ledger"])
    assert rc == 0, ledger
    rc, sealed = run_cli(cli, ["seal-bundle"])
    assert rc == 0, sealed

    cert_serials = {
        c["cert_id"]: c["serial_number"]
        for c in sorted(ledger["issued_certs"], key=lambda x: x["cert_id"])
    }
    report = {
        "task_id": "m06-sec-03-felix-robot",
        "bundle_id": sealed["bundle_id"],
        "issued_certs": sorted(cert_serials.keys()),
        "excluded_certs": sorted(excluded_certs),
        "cert_serials": cert_serials,
        "reclaimed_leases": sorted(reclaimed_leases),
        "rolled_back_drafts": sorted(rolled_back_drafts),
        "bundle_sha256": sealed["bundle_sha256"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "pki_mesh_issuance_report.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
