#!/usr/bin/env python3
"""Reference oracle for m01-med-02."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_cmd: list[str], args: list[str], env: dict[str, str]) -> dict:
    proc = subprocess.run(cli_cmd + args, env=env, capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/organ-loop")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--base-url", default="")
    a = ap.parse_args()

    env = os.environ.copy()
    if a.base_url:
        env["ORGAN_LOOP_URL"] = a.base_url

    cli_cmd = [sys.executable, "-B", a.cli] if a.cli.endswith(".py") else [a.cli]

    run_cli(cli_cmd, ["match-info"], env)
    run_cli(cli_cmd, ["centers"], env)

    while True:
        dec = run_cli(cli_cmd, ["declines"], env)
        pending = [d for d in dec["declines"] if d["status"] == "PENDING_DECLINE"]
        for d in pending:
            run_cli(cli_cmd, ["record-decline", "--organ", d["organ_id"]], env)
        for d in pending:
            run_cli(
                cli_cmd,
                ["cascade", "--organ", d["organ_id"], "--center", d["next_center"], "--candidate", d["next_candidate"]],
                env,
            )
        adv = run_cli(cli_cmd, ["advance"], env)
        if adv.get("converged") is True:
            break

    ver = run_cli(cli_cmd, ["verify-match"], env)
    assert ver.get("ready_to_lock") is True, ver
    locked = run_cli(cli_cmd, ["lock-allocation"], env)

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "organ_allocation_manifest.json").write_text(json.dumps(locked, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
