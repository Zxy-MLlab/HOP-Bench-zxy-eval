#!/usr/bin/env python3
"""Reference oracle for m07-ops-03-wrqgh (CDN Edge TLS Certificate Rollout & Probe Verification Gate)."""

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
    ap.add_argument("--base-url", default="http://127.0.0.1:8994")
    ap.add_argument("--cli-path", default="/usr/local/bin/cdn-tls")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    cli = args.cli_path
    base = args.base_url

    spec = run_cli(cli, base, ["spec"])
    pops_resp = run_cli(cli, base, ["pops"])
    bundle = run_cli(cli, base, ["bundle"])

    run_cli(
        cli,
        base,
        [
            "verify-bundle",
            "--serial",
            bundle["cert_serial"],
            "--chain-sha256",
            bundle["chain_sha256"],
            "--ocsp-id",
            bundle["ocsp_staple_id"],
        ],
    )

    pop_ids = [p["pop_id"] for p in pops_resp["pops"]]
    run_cli(
        cli,
        base,
        ["stage", "--payload", json.dumps({"cert_serial": bundle["cert_serial"], "pop_ids": pop_ids})],
    )

    run_cli(cli, base, ["deploy", "--serial", bundle["cert_serial"]])

    pr1 = run_cli(cli, base, ["probe-readback"])
    assert pr1["probe_status"] == "STALE_POP_DETECTED", pr1
    stale_pop = pr1["stale_pops"][0]["pop_id"]

    diag_resp = run_cli(cli, base, ["pop-diag", "--pop", stale_pop])
    diag = diag_resp["diagnostic"]
    assert diag is not None, diag_resp

    run_cli(
        cli,
        base,
        [
            "repush",
            "--pop",
            stale_pop,
            "--serial",
            bundle["cert_serial"],
            "--ticket",
            diag["ticket_id"],
        ],
    )

    pr2 = run_cli(cli, base, ["probe-readback"])
    assert pr2["probe_status"] == "ALL_POPS_CURRENT", pr2

    audit = run_cli(cli, base, ["preseal-audit"])
    assert audit["audit_passed"] is True, audit

    rollout_digest = audit["rollout_digest"]
    fin = run_cli(cli, base, ["finalize", "--rollout-digest", rollout_digest])
    assert fin["status"] == "FINALIZED", fin

    deliverable = {
        "change_ticket": spec["change_ticket"],
        "cdn_domain": spec["cdn_domain"],
        "cert_serial": bundle["cert_serial"],
        "ocsp_staple_id": bundle["ocsp_staple_id"],
        "repushed_pop": stale_pop,
        "ticket_id": diag["ticket_id"],
        "probe_verified": True,
        "rollout_digest": rollout_digest,
        "pop_serials": audit["pop_serials"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / spec["deliverable_filename"]).write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
