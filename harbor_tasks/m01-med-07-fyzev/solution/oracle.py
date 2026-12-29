#!/usr/bin/env python3
"""Reference oracle for m01-med-07-fyzev."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli: str, base_url: str, args: list[str]) -> dict:
    env = os.environ.copy()
    env["VAX_LOOP_URL"] = base_url
    cmd = [sys.executable, "-B", cli] + args if cli.endswith(".py") else [cli] + args
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
    return json.loads(p.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/vax-loop")
    ap.add_argument("--base-url", default="http://127.0.0.1:9008")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    run_cli(a.cli, a.base_url, ["campaign-info"])
    run_cli(a.cli, a.base_url, ["clinics"])

    while True:
        excs = run_cli(a.cli, a.base_url, ["excursions"])["excursions"]
        for ex in excs:
            if ex["status"] == "REPORTED":
                run_cli(a.cli, a.base_url, ["quarantine-lot", "--excursion", ex["excursion_id"]])
        for ex in excs:
            run_cli(
                a.cli,
                a.base_url,
                [
                    "rebalance",
                    "--excursion", ex["excursion_id"],
                    "--from-clinic", ex["donor_clinic"],
                    "--to-clinic", ex["clinic_id"],
                    "--doses", str(ex["spoiled_doses"]),
                ],
            )
        adv = run_cli(a.cli, a.base_url, ["advance"])
        if adv.get("converged") is True:
            break

    vc = run_cli(a.cli, a.base_url, ["verify-coldchain"])
    assert vc.get("ready_to_seal") is True
    sealed = run_cli(a.cli, a.base_url, ["seal-quota"])

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "vaccine_quota_reconciliation.json").write_text(
        json.dumps(sealed, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
