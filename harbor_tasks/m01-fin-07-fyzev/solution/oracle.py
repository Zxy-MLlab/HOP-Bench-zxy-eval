#!/usr/bin/env python3
"""Reference oracle for m01-fin-07-fyzev."""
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
    ap.add_argument("--cli", default="/usr/local/bin/rev-draw")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--base-url", default="")
    a = ap.parse_args()

    env = os.environ.copy()
    if a.base_url:
        env["REV_DRAW_URL"] = a.base_url

    cli_cmd = [sys.executable, "-B", a.cli] if a.cli.endswith(".py") else [a.cli]

    run_cli(cli_cmd, ["facility"], env)
    run_cli(cli_cmd, ["lenders"], env)

    while True:
        ev = run_cli(cli_cmd, ["events"], env)
        for cb in ev["clawbacks"]:
            if cb["status"] == "PENDING":
                run_cli(cli_cmd, ["clawback", "--lender", cb["lender_id"]], env)
        for tgt in ev["reallocation_targets"]:
            run_cli(cli_cmd, ["reallocate", "--lender", tgt["lender_id"], "--amount", str(tgt["recommended_usd"])], env)
        adv = run_cli(cli_cmd, ["advance"], env)
        if adv.get("converged") is True:
            break

    ver = run_cli(cli_cmd, ["verify"], env)
    assert ver.get("ready_to_finalize") is True, ver
    fin = run_cli(cli_cmd, ["finalize"], env)

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "drawdown_convergence_summary.json").write_text(json.dumps(fin, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
