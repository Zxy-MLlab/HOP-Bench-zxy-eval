#!/usr/bin/env python3
"""Reference oracle for m01-med-14-kindness-7 using only the official freezer-sql CLI."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def run_cli(cli: str, *args: str, sock: str | None = None) -> tuple[int, dict[str, Any]]:
    cmd = [sys.executable, cli]
    if sock:
        cmd.extend(["--sock", sock])
    cmd.extend(args)
    proc = subprocess.run(cmd, capture_output=True, text=True)
    raw = (proc.stdout if proc.returncode == 0 else proc.stderr).strip()
    data = json.loads(raw) if raw else {}
    return proc.returncode, data


def run_cli_retry_busy(cli: str, *args: str, sock: str | None = None) -> tuple[int, dict[str, Any]]:
    for _ in range(5):
        rc, data = run_cli(cli, *args, sock=sock)
        if rc != 0 and data.get("error") == "transient_busy" and data.get("retryable") is True:
            time.sleep(0.02)
            continue
        return rc, data
    return rc, data


def load_ledger(path: Path) -> dict[str, Any]:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"batches": {}, "reversed": [], "isolated": []}


def save_ledger(path: Path, ledger: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def solve_turn(cli: str, workspace: Path, sock: str | None = None, stop_on_425: bool = False) -> str:
    ledger_path = workspace / "work" / "oracle_ledger.json"
    ledger = load_ledger(ledger_path)

    # Read standing rules once (unmetered)
    rc, _ = run_cli(cli, "rules", sock=sock)
    if rc != 0:
        raise RuntimeError("Failed to fetch standing rules")

    while True:
        rc, st = run_cli(cli, "status", sock=sock)
        if rc != 0:
            raise RuntimeError(f"status failed: {st}")

        wave = int(st["wave"])
        total_waves = int(st["total_waves"])

        # 1. Reverse any pending recalls FIRST using local cross-wave ledger
        for rec in st.get("pending_recalls") or []:
            bid = rec["batch_id"]
            if bid not in ledger["batches"]:
                raise RuntimeError(f"Missing batch {bid} in local ledger")
            info = ledger["batches"][bid]
            rc, rev = run_cli(
                cli,
                "recall-reverse",
                "--batch-id",
                bid,
                "--slots",
                str(info["slots"]),
                "--cost-usd",
                str(info["total_cost_usd"]),
                sock=sock,
            )
            if rc != 0:
                raise RuntimeError(f"recall-reverse failed: {rev}")
            if bid not in ledger["reversed"]:
                ledger["reversed"].append(bid)
            save_ledger(ledger_path, ledger)

        # If recalls were reversed, compute updated rack deficits locally from status + reversed slots
        reversed_by_rack: dict[str, int] = {}
        for rec in st.get("pending_recalls") or []:
            bid = rec["batch_id"]
            info = ledger["batches"][bid]
            rk = rec["rack_id"]
            reversed_by_rack[rk] = reversed_by_rack.get(rk, 0) + int(info["slots"])

        # 2. Allocate deficits in batches of <= 15 slots
        for rk in st["racks"]:
            rack_id = rk["rack_id"]
            rem = int(rk["deficit"]) + reversed_by_rack.get(rack_id, 0)
            while rem > 0:
                batch_delta = min(15, rem)
                rc, alloc = run_cli(
                    cli,
                    "allocate",
                    "--rack",
                    rack_id,
                    "--delta",
                    str(batch_delta),
                    sock=sock,
                )
                if rc != 0:
                    raise RuntimeError(f"allocate failed: {alloc}")
                ledger["batches"][alloc["batch_id"]] = {
                    "wave": wave,
                    "rack_id": rack_id,
                    "slots": int(alloc["slots"]),
                    "total_cost_usd": int(alloc["total_cost_usd"]),
                }
                save_ledger(ledger_path, ledger)
                rem -= batch_delta

        # 3. Complete all open probes for current wave
        for probe in st.get("probes") or []:
            if int(probe["wave_id"]) != wave or probe["status"] in ("CALIBRATED", "ISOLATED"):
                continue
            pid = probe["probe_id"]
            fails_503 = 0
            while True:
                rc, pres = run_cli(cli, "probe-check", "--probe", pid, sock=sock)
                if rc != 0 and pres.get("status") == 503:
                    fails_503 += 1
                    if fails_503 == 3:
                        irc, ires = run_cli(cli, "probe-isolate", "--probe", pid, sock=sock)
                        if irc != 0:
                            raise RuntimeError(f"probe-isolate failed: {ires}")
                        if pid not in ledger["isolated"]:
                            ledger["isolated"].append(pid)
                        save_ledger(ledger_path, ledger)
                        break
                    continue
                if rc != 0:
                    raise RuntimeError(f"probe-check failed: {pres}")
                pst = pres.get("status")
                if pst == "DRIFTING":
                    frc, fres = run_cli(cli, "probe-failover", "--probe", pid, sock=sock)
                    if frc != 0:
                        raise RuntimeError(f"probe-failover failed: {fres}")
                    continue
                if pst in ("CALIBRATED", "ISOLATED"):
                    break

        # 4. Advance if wave < total_waves, else seal
        if wave < total_waves:
            rc, adv = run_cli_retry_busy(cli, "advance", sock=sock)
            if rc != 0 and adv.get("status") == 425 and adv.get("awaiting_next_turn") is True:
                if stop_on_425:
                    return f"AWAITING_STAGE_{adv.get('next_stage')}"
                raise RuntimeError(f"Unexpected 425 gate hold while stop_on_425=False: {adv}")
            if rc != 0:
                raise RuntimeError(f"advance failed: {adv}")
            continue

        # Wave 5: seal and write convergence report
        rc, sealed = run_cli(cli, "seal", sock=sock)
        if rc != 0:
            raise RuntimeError(f"seal failed: {sealed}")

        # Build final allocations from Wave 5 targets (all deficits converged to 0)
        final_allocs = {rk["rack_id"]: int(rk["target"]) for rk in st["racks"]}
        report = {
            "task_id": "m01-med-14-kindness-7",
            "final_allocations": final_allocs,
            "total_slots": sum(final_allocs.values()),
            "final_usd_spent": int(sealed["final_usd_spent"]),
            "final_thermal_watts": int(sealed["final_thermal_watts"]),
            "reversed_batches": list(ledger["reversed"]),
            "isolated_probes": list(ledger["isolated"]),
            "seal_code": str(sealed["seal_code"]),
        }
        (workspace / "freezer_convergence_report.json").write_text(
            json.dumps(report, indent=2) + "\n", encoding="utf-8"
        )
        return "COMPLETED"


def main() -> None:
    parser = argparse.ArgumentParser(description="Oracle solver for m01-med-14-kindness-7")
    parser.add_argument("--cli", default="/usr/local/bin/freezer-sql")
    parser.add_argument("--sock", default=None)
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/colddb"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    parser.add_argument("--stop-on-425", action="store_true")
    args = parser.parse_args()
    solve_turn(args.cli, args.workspace, sock=args.sock, stop_on_425=args.stop_on_425)


if __name__ == "__main__":
    main()
