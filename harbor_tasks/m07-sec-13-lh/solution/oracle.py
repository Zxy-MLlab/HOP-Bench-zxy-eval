#!/usr/bin/env python3
"""Reference oracle for m07-sec-13-lh (Zero-Trust mTLS Mesh Policy Publish & Drift Readback)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, args: list[str]) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--base-url", base_url, *args]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8998")
    ap.add_argument("--cli-path", default="/usr/local/bin/mesh-pub")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    cli = args.cli_path
    base = args.base_url

    charter = run_cli(cli, base, ["charter"])
    ns_resp = run_cli(cli, base, ["namespaces"])
    bundle = run_cli(cli, base, ["policy-bundle"])

    run_cli(
        cli,
        base,
        [
            "validate-trust",
            "--revision",
            bundle["policy_revision"],
            "--trust-domain",
            bundle["trust_domain"],
            "--sha256",
            bundle["policy_sha256"],
        ],
    )

    ns_ids = [n["namespace_id"] for n in ns_resp["namespaces"]]
    run_cli(
        cli,
        base,
        [
            "compile-plan",
            "--payload",
            json.dumps({"policy_revision": bundle["policy_revision"], "namespace_ids": ns_ids}),
        ],
    )

    run_cli(cli, base, ["apply", "--revision", bundle["policy_revision"]])

    dr1 = run_cli(cli, base, ["drift-readback"])
    assert dr1["drift_status"] == "DRIFT_DETECTED", dr1
    drifted_ns = dr1["drifted_namespaces"][0]["namespace_id"]

    diag = run_cli(cli, base, ["sidecar-diag", "--ns", drifted_ns])["diagnostic"]
    assert diag and diag.get("resync_token"), diag

    run_cli(
        cli,
        base,
        [
            "resync",
            "--ns",
            drifted_ns,
            "--revision",
            bundle["policy_revision"],
            "--token",
            diag["resync_token"],
        ],
    )

    dr2 = run_cli(cli, base, ["drift-readback"])
    assert dr2["drift_status"] == "ZERO_DRIFT", dr2

    hs = run_cli(cli, base, ["handshake-check"])
    assert hs["status"] == "HANDSHAKES_VERIFIED", hs

    gate = run_cli(cli, base, ["signoff-gate"])
    assert gate["gate_passed"] is True, gate

    att_hash = gate["attestation_hash"]
    sealed = run_cli(cli, base, ["seal", "--attestation-hash", att_hash])
    assert sealed["status"] == "SEALED", sealed

    deliverable = {
        "change_request": charter["change_request"],
        "trust_domain": bundle["trust_domain"],
        "policy_revision": bundle["policy_revision"],
        "cipher_suite_profile": bundle["cipher_suite_profile"],
        "resynced_namespace": drifted_ns,
        "resync_token": diag["resync_token"],
        "drift_readback_clean": True,
        "handshakes_verified": True,
        "attestation_hash": att_hash,
        "namespace_revisions": gate["namespace_revisions"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / charter["deliverable_filename"]).write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
