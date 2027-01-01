#!/usr/bin/env python3
"""Reference oracle for m01-sec-19-ricardoyang210-glitch using the official dep-wave CLI."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any


def run_cli(cli_bin: str, sock: str, args: list[str], allow_error: bool = False) -> tuple[int, dict[str, Any]]:
    cmd = [cli_bin, "--sock", sock, *args]
    for _ in range(5):
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            return 200, json.loads(proc.stdout)
        err_obj = json.loads(proc.stderr) if proc.stderr.strip() else {"status": 500, "error": "empty_stderr"}
        status = int(err_obj.get("status", 500))
        if status == 503 and err_obj.get("retryable") is True and not allow_error:
            time.sleep(0.02)
            continue
        if allow_error:
            return status, err_obj
        raise RuntimeError(f"CLI failed ({proc.returncode}): {cmd} -> {err_obj}")
    raise RuntimeError(f"CLI exhausted retries: {cmd}")


def drain_wave_attestations(cli_bin: str, sock: str, cur_wave: int) -> None:
    st, listing = run_cli(cli_bin, sock, ["attest-list"])
    assert st == 200
    for tk in listing["tickets"]:
        tid = tk["ticket_id"]
        if int(tk["active_wave"]) > cur_wave or tk["status"] in ("SETTLED", "QUARANTINED"):
            continue
        sla = int(tk.get("sla_retries", 0))
        fails = 0
        started = False
        while True:
            pst, _presp = run_cli(cli_bin, sock, ["attest-process", "--ticket", tid], allow_error=True)
            if pst == 200:
                started = True
                break
            if pst == 503:
                fails += 1
                if sla > 0 and fails >= sla:
                    qst, _ = run_cli(cli_bin, sock, ["attest-quarantine", "--ticket", tid])
                    assert qst == 200
                    break
                continue
            raise RuntimeError(f"Unexpected attest-process status {pst} for {tid}")
        if not started:
            continue
        while True:
            est, ev = run_cli(cli_bin, sock, ["attest-events", "--ticket", tid])
            assert est == 200
            if ev.get("status") == "STALLED":
                rst, _ = run_cli(cli_bin, sock, ["attest-reroute", "--ticket", tid])
                assert rst == 200
                continue
            if ev.get("final") is True:
                break


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cli", default="/usr/local/bin/dep-wave")
    ap.add_argument("--sock", default=os.environ.get("DEP_WAVE_SOCK", "/run/dep_patch/orchestrator.sock"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    _, manifest = run_cli(args.cli, args.sock, ["manifest"])
    _, repos_resp = run_cli(args.cli, args.sock, ["repos"])

    # Maintain cross-wave ledger for No-Replay archiving
    ledger: dict[str, dict[str, Any]] = {}
    cur_wave = int(manifest["current_wave"])

    while True:
        # Refresh live repos on wave 4 (or whenever donor_frozen may change)
        if cur_wave > 1:
            _, repos_resp = run_cli(args.cli, args.sock, ["repos"])
        repos = {
            r["repo_id"]: {
                "slots": int(r["runner_slots"]),
                "req": int(r["required_slots"]),
                "frozen": bool(r.get("donor_frozen", False)),
            }
            for r in repos_resp["repos"]
        }

        if cur_wave == 3:
            _, rec_resp = run_cli(args.cli, args.sock, ["recalls"])
            for rc in rec_resp["recalls"]:
                if rc["status"] != "PENDING":
                    continue
                cid = rc["cve_id"]
                info = ledger[cid]
                run_cli(
                    args.cli,
                    args.sock,
                    [
                        "rollback",
                        "--cve", cid,
                        "--pkg", str(info["patched_pkg"]),
                        "--release-slots", str(info["extra_slots"]),
                        "--return-to", str(info["from_repo"]),
                    ],
                )
        else:
            _, reg_resp = run_cli(args.cli, args.sock, ["regressions"])
            regs = sorted(reg_resp["regressions"], key=lambda x: x["cve_id"])
            for ev in regs:
                cid = ev["cve_id"]
                target = ev["target_repo"]
                extra = int(ev["extra_slots"])
                run_cli(args.cli, args.sock, ["pin", "--cve", cid])
                repos[target]["req"] += extra
                ledger[cid] = {
                    "target_repo": target,
                    "patched_pkg": ev["patched_pkg"],
                    "extra_slots": extra,
                }
            for ev in regs:
                cid = ev["cve_id"]
                target = ev["target_repo"]
                extra = int(ev["extra_slots"])
                candidates = [
                    (v["slots"] - v["req"], rid)
                    for rid, v in repos.items()
                    if rid != target and not v["frozen"] and (v["slots"] - v["req"]) >= extra
                ]
                candidates.sort(key=lambda x: (-x[0], x[1]))
                donor = candidates[0][1]
                run_cli(
                    args.cli,
                    args.sock,
                    ["reallocate", "--cve", cid, "--from", donor, "--slots", str(extra)],
                )
                repos[donor]["slots"] -= extra
                repos[target]["slots"] += extra
                ledger[cid]["from_repo"] = donor

        drain_wave_attestations(args.cli, args.sock, cur_wave)
        _, adv = run_cli(args.cli, args.sock, ["advance"])
        if adv.get("converged") is True:
            break
        cur_wave = int(adv["advanced_to_wave"])

    _, gate = run_cli(args.cli, args.sock, ["gate"])
    assert gate.get("ready_to_release") is True, gate
    _, released = run_cli(args.cli, args.sock, ["release"])

    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "dep_patch_convergence.json").write_text(
        json.dumps(released, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
