#!/usr/bin/env python3
"""Reference oracle for m01-med-13-fyzev (Clinical Board Multi-Branch Chart Signoff)."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any


def run_cli(cli: str, *args: str) -> tuple[int, dict[str, Any]]:
    proc = subprocess.run([sys.executable, "-B", cli, *args], capture_output=True, text=True)
    raw = proc.stdout if proc.returncode == 0 else proc.stderr
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = {"raw": raw}
    return proc.returncode, parsed


def run_cli_ok(cli: str, *args: str) -> dict[str, Any]:
    rc, data = run_cli(cli, *args)
    if rc != 0:
        raise RuntimeError(f"CLI failed {args}: rc={rc} data={data}")
    return data


def advance_wave_with_retry(cli: str) -> tuple[bool, dict[str, Any]]:
    """Advance wave, retrying transient_busy 503. Returns (advanced, data)."""
    for _ in range(5):
        rc, data = run_cli(cli, "advance-wave")
        if rc == 0:
            return True, data
        if data.get("http_status") == 503 and data.get("error") == "transient_busy":
            time.sleep(0.02)
            continue
        if data.get("http_status") == 425 and data.get("awaiting_next_turn") is True:
            return False, data
        raise RuntimeError(f"Unexpected advance-wave error: rc={rc} data={data}")
    raise RuntimeError("advance-wave exhausted transient retries")


def main() -> None:
    ap = argparse.ArgumentParser(description="Oracle for m01-med-13-fyzev")
    ap.add_argument("--cli", required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--ledger-file", type=Path, default=None, help="Optional cross-turn ledger file for multi-turn test")
    args = ap.parse_args()

    ledger_path = args.ledger_file or (args.workspace / ".oracle_ledger.json")
    if ledger_path.is_file():
        ledger: dict[str, dict[str, Any]] = json.loads(ledger_path.read_text(encoding="utf-8"))
    else:
        ledger = {}

    def save_ledger() -> None:
        ledger_path.write_text(json.dumps(ledger, indent=2), encoding="utf-8")

    while True:
        st = run_cli_ok(args.cli, "status")
        active_branches = {b["branch"] for b in st["branches"] if b["status"] == "ACTIVE"}

        # 1. Handle any AMENDED_RECALL charts using earliest archived attestation from ledger
        for ch in st["charts"]:
            if ch["status"] == "AMENDED_RECALL":
                cid = ch["chart_id"]
                delta = int(ch["recall_notice"]["delta_rvu"])
                entry = ledger.get(cid)
                if entry is None:
                    # Fallback if baseline mode (non-archived)
                    atts = ch.get("attestations") or []
                    entry = {"orig_code": atts[0]["code"], "orig_rvu": int(atts[0]["rvu_snapshot"])}
                revised_rvu = int(entry["orig_rvu"]) + delta
                run_cli_ok(
                    args.cli,
                    "recall-reconcile",
                    cid,
                    "--orig-code",
                    str(entry["orig_code"]),
                    "--revised-rvu",
                    str(revised_rvu),
                )
                entry["effective_rvu"] = revised_rvu
                entry["recalled"] = True
                save_ledger()

        # 2. Sign or quarantine eligible charts in ACTIVE branches only (never touch BLOCKED_EXTERNAL)
        for ch in st["charts"]:
            cid = ch["chart_id"]
            if ch["branch"] not in active_branches:
                continue
            if ch["status"] in ("SIGNED", "QUARANTINED", "AMENDED_RECALL"):
                continue
            if ch["signed_this_wave"]:
                continue

            rc, resp = run_cli(args.cli, "sign", cid)
            if rc == 0:
                if resp.get("status") == "STALLED":
                    run_cli_ok(args.cli, "reroute", cid)
                    resp = run_cli_ok(args.cli, "sign", cid)
                if cid not in ledger and "attestation_code" in resp:
                    ledger[cid] = {
                        "orig_code": resp["attestation_code"],
                        "orig_rvu": int(resp["rvu_snapshot"]),
                        "effective_rvu": int(resp["rvu_snapshot"]),
                        "recalled": False,
                    }
                    save_ledger()
            elif resp.get("http_status") == 503 and resp.get("error") == "external_consult_unavailable":
                attempts = int(resp.get("attempts", 1))
                while attempts < 3:
                    rc2, resp2 = run_cli(args.cli, "sign", cid)
                    if rc2 != 0 and resp2.get("http_status") == 503:
                        attempts = int(resp2.get("attempts", attempts + 1))
                    else:
                        raise RuntimeError(f"Unexpected response on 503 retry for {cid}: {resp2}")
                run_cli_ok(args.cli, "quarantine", cid, "--reason", "EXTERNAL_UNREACHABLE")
                ledger.setdefault(cid, {})["quarantined"] = True
                save_ledger()
            else:
                raise RuntimeError(f"Unexpected sign failure for {cid}: rc={rc} resp={resp}")

        # 3. Check if final convergence has been reached
        if int(st["wave"]) >= 4:
            vc = run_cli_ok(args.cli, "verify-convergence")
            if vc.get("converged") is True:
                sl = run_cli_ok(args.cli, "seal-docket")
                # Build closure JSON deterministically from ledger + final seal
                charts_signed = sorted(
                    cid for cid, info in ledger.items() if not info.get("quarantined")
                )
                charts_quarantined = sorted(
                    cid for cid, info in ledger.items() if info.get("quarantined")
                )
                reconciled_recalls = {
                    cid: int(info["effective_rvu"])
                    for cid, info in sorted(ledger.items())
                    if info.get("recalled")
                }
                total_rvu = sum(int(ledger[cid]["effective_rvu"]) for cid in charts_signed)
                report = {
                    "task_id": "m01-med-13-fyzev",
                    "waves_completed": int(sl["waves_completed"]),
                    "branches_cleared": sorted(b["branch"] for b in st["branches"]),
                    "charts_signed": charts_signed,
                    "charts_quarantined": charts_quarantined,
                    "reconciled_recalls": reconciled_recalls,
                    "total_effective_rvu": total_rvu,
                    "overshoot_count": 0,
                    "seal": sl["seal"],
                }
                (args.workspace / "clinical_signoff_closure.json").write_text(
                    json.dumps(report, indent=2) + "\n", encoding="utf-8"
                )
                if ledger_path.is_file() and args.ledger_file is None:
                    ledger_path.unlink()
                return

        # 4. Otherwise advance wave; if 425 gate hold, exit cleanly for next turn
        advanced, _ = advance_wave_with_retry(args.cli)
        if not advanced:
            return


if __name__ == "__main__":
    main()
