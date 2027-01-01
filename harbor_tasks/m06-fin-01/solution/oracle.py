#!/usr/bin/env python3
"""Independent dynamic oracle for m06-fin-01 using official clr-cli."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path


def run_cli(cli_cmd: list[str], base_url: str, *args: str) -> tuple[int, dict | None, str]:
    cmd = [*cli_cmd, "--base-url", base_url, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout), proc.stderr
    return proc.returncode, None, proc.stderr


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8963")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--cli", default=None, help="Path to clr-cli executable or clr_cli.py")
    a = ap.parse_args()

    if a.cli:
        cli_path = Path(a.cli)
        cli_cmd = [sys.executable, str(cli_path)] if cli_path.suffix == ".py" else [str(cli_path)]
    elif shutil.which("clr-cli"):
        cli_cmd = ["clr-cli"]
    else:
        local_cli = Path(__file__).resolve().parent.parent / "environment/cli/clr_cli.py"
        cli_cmd = [sys.executable, str(local_cli)]

    rc, batch, err = run_cli(cli_cmd, a.base_url, "batch")
    if rc != 0 or not batch:
        raise RuntimeError(f"batch failed: {err}")

    tranche_summary = {}
    all_settled_ids = []
    total_usd = 0

    for tr in batch["tranches"]:
        tid = tr["tranche_id"]
        rc, res_data, err = run_cli(cli_cmd, a.base_url, "reserve", "--tranche", tid)
        if rc != 0 or not res_data:
            raise RuntimeError(f"reserve {tid} failed: {err}")

        tokens = {r["tx_id"]: r["reservation_token"] for r in res_data["reservations"]}
        etags = {r["tx_id"]: r["etag"] for r in res_data["reservations"]}
        cp_seq = int(tr.get("checkpoint_seq", 0))
        pending_ids = [t["tx_id"] for t in tr["transfers"]]

        for _ in range(10):
            if not pending_ids:
                break
            items = [
                {"tx_id": tx, "reservation_token": tokens[tx], "etag": etags[tx]}
                for tx in pending_ids
            ]
            rc, _, _ = run_cli(
                cli_cmd,
                a.base_url,
                "commit-tranche",
                tid,
                "--checkpoint-seq",
                str(cp_seq),
                "--items-json",
                json.dumps(items),
            )
            if rc == 0:
                pending_ids = []
                break
            # Fault occurred: inspect authoritative checkpoint & objective incident telemetry
            rc_cp, cp_data, err_cp = run_cli(cli_cmd, a.base_url, "checkpoint", tid)
            if rc_cp != 0 or not cp_data:
                raise RuntimeError(f"checkpoint {tid} failed: {err_cp}")
            run_cli(cli_cmd, a.base_url, "incident", tid)
            cp_seq = int(cp_data["checkpoint_seq"])
            pending_ids = list(cp_data["uncommitted_tx_ids"])
            for it in cp_data["items"]:
                etags[it["tx_id"]] = it["etag"]
        else:
            raise RuntimeError(f"exhausted recovery attempts for {tid}")

        t_usd = sum(int(t["amount_usd"]) for t in tr["transfers"])
        tranche_summary[tid] = {"settled_count": len(tr["transfers"]), "settled_usd": t_usd}
        all_settled_ids.extend(t["tx_id"] for t in tr["transfers"])
        total_usd += t_usd

    rc, ledger, err = run_cli(cli_cmd, a.base_url, "ledger")
    if rc != 0 or not ledger:
        raise RuntimeError(f"ledger failed: {err}")
    if ledger.get("double_settlement_count", 0) != 0:
        raise RuntimeError(f"double settlements detected: {ledger}")

    rc, closed, err = run_cli(cli_cmd, a.base_url, "close")
    if rc != 0 or not closed:
        raise RuntimeError(f"close failed: {err}")

    rep = {
        "task_id": "m06-fin-01",
        "settled_tx_ids": sorted(all_settled_ids),
        "tranche_summary": tranche_summary,
        "total_settled_usd": total_usd,
        "double_settlements": 0,
        "seal": closed["seal"],
    }
    (a.workspace / "clearing_2pc_report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
