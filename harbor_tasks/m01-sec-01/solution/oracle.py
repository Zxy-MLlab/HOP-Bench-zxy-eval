#!/usr/bin/env python3
"""Reference oracle for m01-sec-01 (DDoS Scrubbing Bandwidth Convergence Loop)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def call_cli(cli: str, base_url: str | None, args: list[str]) -> dict:
    env = os.environ.copy()
    if base_url:
        env["DDOS_LOOP_URL"] = base_url
    cmd = [sys.executable, "-B", cli] + args if cli.endswith(".py") else [cli] + args
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
    return json.loads(p.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/ddos-loop")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    call_cli(a.cli, a.base_url, ["status"])
    call_cli(a.cli, a.base_url, ["prefixes"])

    while True:
        shifts = call_cli(a.cli, a.base_url, ["shifts"])
        directives = shifts.get("directives", [])
        for d in directives:
            if d["action"] == "reclaim" and not d["done"]:
                call_cli(a.cli, a.base_url, ["reclaim", "--prefix", d["prefix_id"], "--gbps", str(d["gbps"])])
        for d in directives:
            if d["action"] == "assign" and not d["done"]:
                call_cli(a.cli, a.base_url, ["assign", "--prefix", d["prefix_id"], "--gbps", str(d["gbps"])])
        adv = call_cli(a.cli, a.base_url, ["advance"])
        if adv.get("converged"):
            break

    chk = call_cli(a.cli, a.base_url, ["check-convergence"])
    assert chk.get("ready_to_seal") is True
    sealed = call_cli(a.cli, a.base_url, ["seal"])

    a.workspace.mkdir(parents=True, exist_ok=True)
    out = a.workspace / "ddos_mitigation_report.json"
    out.write_text(json.dumps(sealed, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
