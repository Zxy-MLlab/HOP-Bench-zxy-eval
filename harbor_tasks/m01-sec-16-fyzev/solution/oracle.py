#!/usr/bin/env python3
"""Reference oracle for m01-sec-16-fyzev (uses soc-loop thin CLI)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def run_cli(cli_cmd: list[str], env: dict[str, str], *args: str) -> dict:
    proc = subprocess.run([*cli_cmd, *args], capture_output=True, text=True, env=env, check=True)
    return json.loads(proc.stdout.strip())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/soc-loop")
    ap.add_argument("--daemon-url", default="http://127.0.0.1:9014")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    env = os.environ.copy()
    env["SOC_LOOP_URL"] = a.daemon_url
    cli_path = Path(a.cli)
    cli_cmd = [sys.executable, "-B", str(cli_path)] if cli_path.suffix == ".py" else [str(cli_path)]

    run_cli(cli_cmd, env, "shift-info")
    pods_resp = run_cli(cli_cmd, env, "pods")
    pods = {
        p["pod_id"]: {"cap": int(p["analyst_capacity"]), "alerts": int(p["active_alerts"])}
        for p in pods_resp["pods"]
    }

    while True:
        q = run_cli(cli_cmd, env, "fp-queue")
        bulletins = q["bulletins"]
        for b in bulletins:
            fid = b["fp_id"]
            src = b["source_pod"]
            cnt = int(b["dismissed_alerts"])
            run_cli(cli_cmd, env, "dismiss-fp", "--fp", fid)
            pods[src]["alerts"] -= cnt

        for b in bulletins:
            fid = b["fp_id"]
            src = b["source_pod"]
            cnt = int(b["dismissed_alerts"])
            overloaded = [
                (v["alerts"] - v["cap"], pid)
                for pid, v in pods.items()
                if v["alerts"] > v["cap"]
            ]
            overloaded.sort(key=lambda x: (-x[0], x[1]))
            dst = overloaded[0][1]
            run_cli(
                cli_cmd,
                env,
                "reassign-capacity",
                "--fp",
                fid,
                "--from-pod",
                src,
                "--to-pod",
                dst,
                "--slots",
                str(cnt),
            )
            pods[src]["cap"] -= cnt
            pods[dst]["cap"] += cnt

        adv = run_cli(cli_cmd, env, "advance")
        if adv.get("converged") is True:
            break

    ver = run_cli(cli_cmd, env, "verify-queue")
    assert ver.get("ready_to_close") is True
    closed = run_cli(cli_cmd, env, "close-shift")

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "soc_triage_convergence.json").write_text(
        json.dumps(closed, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
