#!/usr/bin/env python3
"""Reference oracle for m01-sec-03-renpeng (Zero-Trust Micro-Segmentation Quarantine Loop)."""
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
        env["SEG_LOOP_URL"] = base_url
    cmd = [sys.executable, "-B", cli] + args if cli.endswith(".py") else [cli] + args
    p = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
    return json.loads(p.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/seg-loop")
    ap.add_argument("--base-url", default=None)
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    call_cli(a.cli, a.base_url, ["posture"])
    call_cli(a.cli, a.base_url, ["zones"])

    while True:
        deps = call_cli(a.cli, a.base_url, ["dependencies"])
        actions = deps.get("actions", [])
        for act in actions:
            if act["action"] == "release" and not act["done"]:
                call_cli(a.cli, a.base_url, ["release", "--zone", act["zone_id"]])
        for act in actions:
            if act["action"] == "quarantine" and not act["done"]:
                call_cli(a.cli, a.base_url, ["quarantine", "--zone", act["zone_id"]])
        adv = call_cli(a.cli, a.base_url, ["advance"])
        if adv.get("converged"):
            break

    chk = call_cli(a.cli, a.base_url, ["audit-ready"])
    assert chk.get("ready_to_certify") is True
    cert = call_cli(a.cli, a.base_url, ["certify"])

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "microseg_quarantine_ledger.json").write_text(json.dumps(cert, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
