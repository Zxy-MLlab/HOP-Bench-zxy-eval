#!/usr/bin/env python3
"""Reference oracle for m01-med-07-fyzev (Municipal Vaccine Cold-Chain Dispatch)."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

PRIORITY_RANK = {"CRITICAL": 3, "URGENT": 2, "ROUTINE": 1}
RETRY_CEILING = {"CLASS_A": 3, "CLASS_B": 2}


def call_cli(cli: str, sock: str, args: list[str], allow_err: bool = False) -> tuple[int, dict]:
    env = os.environ.copy()
    env["VAX_SOCK_PATH"] = sock
    cmd = [sys.executable, "-B", cli] + args if cli.endswith(".py") else [cli] + args
    for _ in range(4):
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
        if proc.returncode == 0:
            return 0, json.loads(proc.stdout)
        err_obj = json.loads(proc.stderr) if proc.stderr.strip() else {"status_code": 500, "error": "empty_stderr"}
        if err_obj.get("error") == "transient_busy" and err_obj.get("retryable") is True:
            time.sleep(0.02)
            continue
        if allow_err:
            return proc.returncode, err_obj
        raise RuntimeError(f"CLI failed ({cmd}): {err_obj}")
    raise RuntimeError(f"CLI retries exhausted: {cmd}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/vax-loop")
    ap.add_argument("--sock", default=os.environ.get("VAX_SOCK_PATH", "/run/vax-coldchain/daemon.sock"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    a = ap.parse_args()

    # Baseline inspection
    call_cli(a.cli, a.sock, ["wave-status"])
    _, cl_data = call_cli(a.cli, a.sock, ["clinics"])
    clinics = {c["clinic_id"]: dict(c) for c in cl_data["clinics"]}

    # Cross-round dispatch ledger (essential under No-Replay Archiving)
    ledger: dict[str, dict] = {}

    while True:
        _, al = call_cli(a.cli, a.sock, ["alerts"])
        rnd = int(al["round"])

        # Re-read clinics if mid-campaign directives arrived
        if al["directives"]:
            _, cl_data = call_cli(a.cli, a.sock, ["clinics"])
            clinics = {c["clinic_id"]: dict(c) for c in cl_data["clinics"]}

        # 1. Quarantine active excursions
        for exc in al["excursions"]:
            if exc["status"] == "REPORTED":
                call_cli(a.cli, a.sock, ["quarantine-lot", "--excursion", exc["excursion_id"]])
                cid = exc["clinic_id"]
                clinics[cid]["usable_doses"] -= int(exc["spoiled_doses"])
                clinics[cid]["shortfall"] = max(0, clinics[cid]["target_doses"] - clinics[cid]["usable_doses"])

        # 2. Execute retroactive recalls from cross-round ledger
        for rec in al["retroactive_recalls"]:
            if rec["status"] == "PENDING":
                orig = ledger[rec["orig_dispatch_id"]]
                call_cli(
                    a.cli,
                    a.sock,
                    [
                        "recall-lot",
                        "--recall",
                        rec["recall_id"],
                        "--lot",
                        orig["lot_code"],
                        "--from-depot",
                        orig["depot_id"],
                        "--doses",
                        str(orig["doses"]),
                    ],
                )
                cid = rec["clinic_id"]
                clinics[cid]["usable_doses"] -= int(orig["doses"])
                clinics[cid]["shortfall"] = max(0, clinics[cid]["target_doses"] - clinics[cid]["usable_doses"])

        # 3. Clear all Thermal QA Gates in current wave
        _, qa_data = call_cli(a.cli, a.sock, ["qa-gates"])
        released_gates: list[dict] = []
        for g in qa_data["gates"]:
            gid = g["gate_id"]
            tier = g["sensor_tier"]
            ceiling = RETRY_CEILING[tier]
            fails = 0
            started = False
            for _ in range(ceiling):
                rc, resp = call_cli(a.cli, a.sock, ["qa-start", "--gate", gid], allow_err=True)
                if rc == 0:
                    started = True
                    break
                if resp.get("status_code") == 503 and resp.get("error") == "thermal_probe_timeout":
                    fails += 1
                    continue
                raise RuntimeError(f"Unexpected qa-start error for {gid}: {resp}")
            if fails == ceiling and not started:
                call_cli(a.cli, a.sock, ["qa-isolate", "--gate", gid])
                continue

            while True:
                _, poll = call_cli(a.cli, a.sock, ["qa-poll", "--gate", gid])
                if poll.get("status") == "STALLED":
                    call_cli(a.cli, a.sock, ["qa-reroute", "--gate", gid])
                    continue
                if poll.get("final") is True:
                    released_gates.append(dict(g))
                    break

        # 4. Dispatch shortfalls in strict priority order, matching shelf-life constraint
        needy = [c for c in clinics.values() if c["shortfall"] > 0]
        needy.sort(key=lambda c: (-PRIORITY_RANK[c["priority_tier"]], c["clinic_id"]))
        for c in needy:
            need = int(c["shortfall"])
            min_shelf = int(c["min_shelf_life_days"])
            # Pick released gate with smallest sufficient shelf life (conserves long-shelf lots for strict clinics)
            candidates = [
                g for g in released_gates if int(g["shelf_life_days"]) >= min_shelf and int(g["available_doses"]) >= need
            ]
            candidates.sort(key=lambda g: (int(g["shelf_life_days"]), g["gate_id"]))
            chosen = candidates[0]
            _, dsp = call_cli(
                a.cli,
                a.sock,
                [
                    "dispatch",
                    "--clinic",
                    c["clinic_id"],
                    "--gate",
                    chosen["gate_id"],
                    "--lot",
                    chosen["lot_code"],
                    "--doses",
                    str(need),
                ],
            )
            chosen["available_doses"] -= need
            c["usable_doses"] += need
            c["shortfall"] = 0
            ledger[dsp["dispatch_id"]] = dsp

        # 5. Advance wave
        _, adv = call_cli(a.cli, a.sock, ["advance"])
        if adv.get("converged") is True:
            break

    # Verify & Seal
    _, vc = call_cli(a.cli, a.sock, ["verify-coldchain"])
    assert vc.get("ready_to_seal") is True, f"verify-coldchain not ready: {vc}"
    _, sealed = call_cli(a.cli, a.sock, ["seal-manifest"])

    a.workspace.mkdir(parents=True, exist_ok=True)
    (a.workspace / "vaccine_quota_reconciliation.json").write_text(
        json.dumps(sealed, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
