#!/usr/bin/env python3
"""Reference oracle solver for m08-fin-07-fyzev using the thin liq-sweep CLI."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

APPLICABLE = {"RTGS_INFLOW", "SWEEP_OUTFLOW", "REPO_TOPUP"}


def run_cli(cli_cmd: list[str], args: list[str], env: dict[str, str]) -> dict:
    proc = subprocess.run(
        cli_cmd + args,
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return json.loads(proc.stdout)


def apply_instructions(balances: dict[str, int], instructions: list[dict]) -> dict[str, int]:
    out = dict(balances)
    for ins in instructions:
        if ins["instruction_type"] in APPLICABLE:
            out[ins["bank"]] += int(ins["delta_usd"])
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8977")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli-path", default="/usr/local/bin/liq-sweep")
    args = ap.parse_args()

    env = dict(os.environ)
    env["LIQ_SWEEP_URL"] = args.base_url.rstrip("/")
    cli_path = Path(args.cli_path)
    cli_cmd = [sys.executable, "-B", str(cli_path)] if cli_path.suffix == ".py" else [str(cli_path)]

    # Window 1: MORNING
    opening = run_cli(cli_cmd, ["opening"], env)
    morn_ins = run_cli(cli_cmd, ["window", "--window", "MORNING"], env)
    morn_bal = apply_instructions(opening["opening_liquidity_usd"], morn_ins["instructions"])
    morn_ho = run_cli(
        cli_cmd,
        ["handoff", "--balances-json", json.dumps(morn_bal, sort_keys=True)],
        env,
    )

    # Window 2: MIDDAY (reload MORNING checkpoint after /workspace/work wipe & /opening lock)
    morn_cp = run_cli(cli_cmd, ["checkpoint", "--window", "MORNING"], env)
    mid_ins = run_cli(cli_cmd, ["window", "--window", "MIDDAY"], env)
    mid_bal = apply_instructions(morn_cp["liquidity_usd"], mid_ins["instructions"])
    mid_ho = run_cli(
        cli_cmd,
        [
            "handoff",
            "--balances-json",
            json.dumps(mid_bal, sort_keys=True),
            "--parent-digest",
            morn_cp["digest"],
        ],
        env,
    )

    # Window 3: EOD (reload MIDDAY checkpoint)
    mid_cp = run_cli(cli_cmd, ["checkpoint", "--window", "MIDDAY"], env)
    eod_ins = run_cli(cli_cmd, ["window", "--window", "EOD"], env)
    eod_bal = apply_instructions(mid_cp["liquidity_usd"], eod_ins["instructions"])
    eod_ho = run_cli(
        cli_cmd,
        [
            "handoff",
            "--balances-json",
            json.dumps(eod_bal, sort_keys=True),
            "--parent-digest",
            mid_cp["digest"],
        ],
        env,
    )

    # Close clearing cycle
    closed = run_cli(cli_cmd, ["close", "--final-digest", eod_ho["digest"]], env)
    buffers = mid_cp["target_buffer_usd"]
    breach = sorted(k for k, v in eod_bal.items() if v < buffers[k])

    deliverable = {
        "task_id": "m08-fin-07-fyzev",
        "final_liquidity_usd": eod_bal,
        "total_clearing_liquidity_usd": sum(eod_bal.values()),
        "buffer_breach_banks": breach,
        "window_digests": {
            "MORNING": morn_ho["digest"],
            "MIDDAY": mid_ho["digest"],
            "EOD": eod_ho["digest"],
        },
        "clearing_seal": closed["clearing_seal"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "clearing_liquidity_sweep.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
