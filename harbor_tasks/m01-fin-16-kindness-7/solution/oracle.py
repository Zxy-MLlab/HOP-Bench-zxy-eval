#!/usr/bin/env python3
"""Reference oracle solution for m01-fin-16-kindness-7 using refund-cli."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

BRANCHES = ("M-NORTH", "M-SOUTH", "M-EAST")


def _cli_path() -> str:
    env_cli = os.environ.get("REFUND_CLI")
    if env_cli:
        return env_cli
    if Path("/usr/local/bin/refund-cli").exists():
        return "/usr/local/bin/refund-cli"
    return str(Path(__file__).resolve().parents[1] / "environment/cli/refund-cli")


def run_cli(*args: str, allow_425: bool = False) -> tuple[int, dict[str, Any]]:
    cli = _cli_path()
    cmd = [sys.executable, "-B", cli, *args] if cli.endswith("refund-cli") else [cli, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode == 0:
        return 200, json.loads(proc.stdout)
    err = json.loads(proc.stderr) if proc.stderr.strip() else {"http_status": 0}
    status = int(err.get("http_status", 0))
    if allow_425 and status == 425:
        return 425, err
    raise RuntimeError(f"refund-cli {' '.join(args)} failed (status={status}): {err}")


def compute_branch(branch_state: dict[str, Any]) -> tuple[dict[str, list[int]], list[int]]:
    funds = branch_state["funds"]
    claims = branch_state["claims"]
    payments = branch_state["payments"]

    net_paid: dict[str, int] = {}
    for cid, amt, st in payments.values():
        if st == "POSTED":
            net_paid[cid] = net_paid.get(cid, 0) + int(amt)

    avail = max(0, int(funds[0]) - int(funds[1]))
    rem = avail
    items: dict[str, list[int]] = {}
    eligible = sorted(
        (int(v[0]), cid, int(v[1]))
        for cid, v in claims.items()
        if v[2] == "OPEN"
    )
    for _day, cid, req in eligible:
        need = max(0, req - net_paid.get(cid, 0))
        if need > 0:
            alloc = min(rem, need)
            items[cid] = [alloc, need - alloc]
            rem -= alloc
    return items, [avail - rem, rem]


def solve_oracle(workspace: Path | None = None) -> dict[str, Any]:
    ws = workspace or Path(os.environ.get("HOP_WORKSPACE", "/workspace"))
    ledger: dict[str, dict[str, Any]] = {
        b: {
            "versions": {},
            "funds": [0, 0],
            "claims": {},
            "payments": {},
            "last_items": {},
            "last_receipts": {},
            "last_totals": [0, 0],
        }
        for b in BRANCHES
    }
    all_recalls: dict[str, int] = {}

    run_cli("rules")

    while True:
        _, st = run_cli("status")
        for b in BRANCHES:
            binfo = st["branches"][b]
            if binfo["status"] != "ACTIVE" or binfo["committed_this_wave"]:
                continue
            cursor = 0
            while True:
                _, page = run_cli("fetch-feed", "--branch", b, "--cursor", str(cursor))
                for rec in page["records"]:
                    kp = f"{rec['kind']}:{rec['key']}"
                    ver = int(rec["version"])
                    if ver > ledger[b]["versions"].get(kp, 0):
                        ledger[b]["versions"][kp] = ver
                        if rec["kind"] == "funds":
                            ledger[b]["funds"] = list(rec["value"])
                        elif rec["kind"] == "claim":
                            ledger[b]["claims"][rec["key"]] = list(rec["value"])
                        elif rec["kind"] == "payment":
                            ledger[b]["payments"][rec["key"]] = list(rec["value"])
                if not page["has_more"]:
                    break
                cursor = int(page["next_cursor"])

            items, totals = compute_branch(ledger[b])
            prev_items = ledger[b]["last_items"]
            prev_rcps = ledger[b]["last_receipts"]
            recalls: dict[str, int] = {}
            for cid, old_val in prev_items.items():
                old_rcp = prev_rcps[cid]
                if cid not in items:
                    recalls[old_rcp] = max(0, int(old_val[0]))
                elif items[cid] != old_val:
                    recalls[old_rcp] = max(0, int(old_val[0]) - int(items[cid][0]))

            payload = {"items": items, "totals": totals, "recalls": recalls}
            _, resp = run_cli("commit-branch", "--branch", b, "--payload", json.dumps(payload, sort_keys=True))
            ledger[b]["last_items"] = items
            ledger[b]["last_totals"] = totals
            ledger[b]["last_receipts"] = resp["receipts"]
            all_recalls.update(recalls)

        if int(st["current_wave"]) < int(st["total_waves"]):
            code, _ = run_cli("advance", allow_425=True)
            if code == 425:
                return {"paused_on_gate": True, "wave": st["current_wave"]}
        else:
            break

    _, close_resp = run_cli("close-settlement")
    report = {
        "seal_tag": close_resp["seal_tag"],
        "seal_commit": close_resp["seal_commit"],
        "branch_commit_counts": close_resp["branch_commit_counts"],
        "branches": {
            b: {
                "items": ledger[b]["last_items"],
                "totals": ledger[b]["last_totals"],
                "receipts": ledger[b]["last_receipts"],
            }
            for b in BRANCHES
        },
        "all_recalls": all_recalls,
    }
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "refund_clearing_report.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return report


if __name__ == "__main__":
    solve_oracle()
