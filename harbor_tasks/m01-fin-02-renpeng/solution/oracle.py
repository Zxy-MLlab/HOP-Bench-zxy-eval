#!/usr/bin/env python3
"""Reference oracle for m01-fin-02-renpeng (invokes zero-secret thin CLI fut-rebal)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_path: Path, base_url: str, *args: str) -> dict:
    env = os.environ.copy()
    env["FUT_REBAL_URL"] = base_url
    proc = subprocess.run(
        [sys.executable, "-B", str(cli_path), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(proc.stdout)


def main() -> None:
    default_cli = Path("/usr/local/bin/fut-rebal")
    if not default_cli.exists():
        default_cli = Path(__file__).resolve().parent.parent / "environment/cli/fut-rebal"

    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:9002")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", type=Path, default=default_cli)
    args = ap.parse_args()
    args.workspace.mkdir(parents=True, exist_ok=True)

    run_cli(args.cli, args.base_url, "rules")

    while True:
        pool = run_cli(args.cli, args.base_url, "pool")
        cur_round = int(pool["round"])
        members = pool["members"]

        for m in members:
            if m["status"] == "ACTIVE" and int(m["stale_flag"]) == 1:
                run_cli(args.cli, args.base_url, "disqualify", m["member_id"])

        calls: dict[str, int] = {}
        for m in members:
            if m["status"] != "ACTIVE" or int(m["stale_flag"]) == 1:
                continue
            req = int(m["gross_exposure_k"]) // 2
            deficit = max(0, req - int(m["posted_margin_k"]))
            if deficit > 0:
                calls[m["member_id"]] = deficit

        run_cli(args.cli, args.base_url, "call-margin", "--round", str(cur_round), "--calls-json", json.dumps(calls))
        adv = run_cli(args.cli, args.base_url, "advance")
        if adv.get("converged") is True:
            break

    closed = run_cli(args.cli, args.base_url, "close")
    deliverable = {
        "pool_id": closed["pool_id"],
        "rounds_executed": closed["rounds_executed"],
        "active_members": closed["active_members"],
        "disqualified_members": closed["disqualified_members"],
        "total_margin_called_k": closed["total_margin_called_k"],
        "final_active_posted_k": closed["final_active_posted_k"],
        "converged": closed["converged"],
        "closed": closed["closed"],
        "rebalance_checksum": closed["rebalance_checksum"],
    }
    (args.workspace / "futures_margin_rebalance.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
