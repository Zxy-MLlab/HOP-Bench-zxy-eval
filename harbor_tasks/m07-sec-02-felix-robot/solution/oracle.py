#!/usr/bin/env python3
"""Reference oracle for m07-sec-02-felix-robot using thin CLI sbom-gate."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: str, base_url: str, *cli_args: str, stdin_obj=None) -> dict:
    cmd = [sys.executable, "-B", cli_path, "--base-url", base_url, *cli_args]
    inp = json.dumps(stdin_obj) if stdin_obj is not None else None
    proc = subprocess.run(cmd, input=inp, text=True, capture_output=True, check=True)
    return json.loads(proc.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/sbom-gate")
    ap.add_argument("--base-url", default="http://127.0.0.1:8996")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    images = run_cli(args.cli, args.base_url, "images")["images"]
    sboms = {s["image_id"]: s for s in run_cli(args.cli, args.base_url, "sboms")["sboms"]}
    policy = run_cli(args.cli, args.base_url, "policy")
    waived_ids = {w["image_id"] for w in run_cli(args.cli, args.base_url, "waivers")["active_waivers"]}

    allowed_fmts = set(policy["allowed_sbom_formats"])
    max_cves = int(policy["max_critical_cves"])
    block_copyleft = bool(policy["block_copyleft"])
    req_maint = bool(policy["require_maintainer_sig"])

    eligible = []
    rejected = {}
    for img in sorted(images, key=lambda x: x["image_id"]):
        iid = img["image_id"]
        sb = sboms[iid]
        if img["sbom_format"] not in allowed_fmts:
            rejected[iid] = "UNSUPPORTED_SBOM_FORMAT"
        elif block_copyleft and sb["copyleft_violation"]:
            rejected[iid] = "COPYLEFT_LICENSE_BLOCKED"
        elif req_maint and not img["maintainer_signed"]:
            rejected[iid] = "MISSING_MAINTAINER_SIG"
        elif int(img["critical_cves"]) > max_cves and iid not in waived_ids:
            rejected[iid] = "CRITICAL_CVE_EXCEEDED"
        else:
            eligible.append(
                {
                    "image_id": iid,
                    "oci_digest": img["oci_digest"],
                    "sbom_sha256": sb["sbom_sha256"],
                }
            )

    run_cli(
        args.cli,
        args.base_url,
        "evaluate",
        stdin_obj={"eligible_images": [e["image_id"] for e in eligible], "rejected_images": rejected},
    )
    run_cli(
        args.cli,
        args.base_url,
        "sign",
        stdin_obj={
            "signing_key_id": policy["signing_key_id"],
            "images": eligible,
            "rejected_images": rejected,
        },
    )
    run_cli(args.cli, args.base_url, "sync-status")
    rb1 = run_cli(args.cli, args.base_url, "readback")

    resigned = []
    for entry in rb1["entries"]:
        if entry["admission_status"] != "VERIFIED":
            run_cli(
                args.cli,
                args.base_url,
                "resign",
                "--image-id",
                entry["image_id"],
                "--oci-digest",
                entry["oci_digest"],
                "--sbom-sha256",
                entry["sbom_sha256"],
                "--reason",
                "REKOR_ENTRY_MISSING",
            )
            resigned.append(entry["image_id"])

    rb2 = run_cli(args.cli, args.base_url, "readback")
    assert rb2["all_verified"] is True and rb2["unverified_count"] == 0

    seal = run_cli(args.cli, args.base_url, "seal")
    deliverable = {
        "task_id": "m07-sec-02-felix-robot",
        "signing_key_id": policy["signing_key_id"],
        "admitted_images": sorted(e["image_id"] for e in eligible),
        "rejected_images": {k: rejected[k] for k in sorted(rejected)},
        "resigned_images": sorted(resigned),
        "verified_signatures": {k: seal["verified_signatures"][k] for k in sorted(seal["verified_signatures"])},
        "readback_verified": seal["readback_verified"],
        "release_seal": seal["release_seal"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "sbom_admission_certificate.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
