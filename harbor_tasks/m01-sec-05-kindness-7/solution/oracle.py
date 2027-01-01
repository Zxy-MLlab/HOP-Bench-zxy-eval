#!/usr/bin/env python3
"""Reference oracle solver for m01-sec-05-kindness-7 using official exc-ctl CLI."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Callable


def _resolve_cli() -> list[str]:
    env_bin = os.getenv("EXC_CTL_BIN")
    if env_bin:
        return [sys.executable, "-B", env_bin] if env_bin.endswith(".py") or not os.access(env_bin, os.X_OK) else [env_bin]
    installed = Path("/usr/local/bin/exc-ctl")
    if installed.exists():
        return [str(installed)]
    local_cli = Path(__file__).resolve().parents[1] / "environment/cli/exc-ctl"
    return [sys.executable, "-B", str(local_cli)]


def run_cli(args: list[str], env: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    cmd = _resolve_cli() + args
    proc = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout)
    err = json.loads(proc.stderr) if proc.stderr.strip() else {"status": 500, "error": {"code": "CLI_FAILED"}}
    return proc.returncode, err


def call_with_retry(args: list[str], env: dict[str, str] | None = None) -> dict[str, Any]:
    while True:
        rc, data = run_cli(args, env=env)
        if rc == 0:
            return data
        err = data.get("error") or {}
        if rc == 3 or err.get("retryable") is True:
            continue
        raise RuntimeError(f"exc-ctl {' '.join(args)} failed (rc={rc}): {data}")


def advance_with_gate_callback(
    env: dict[str, str] | None = None,
    on_gate_425: Callable[[int, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    attempts = 0
    while True:
        rc, data = run_cli(["advance-stage"], env=env)
        if rc == 0:
            return data
        err = data.get("error") or {}
        if rc == 2 or data.get("status") == 425 or err.get("awaiting_next_turn"):
            attempts += 1
            if on_gate_425 is None:
                raise RuntimeError(f"Stage gated (425) with no gate release handler: {data}")
            on_gate_425(attempts, data)
            continue
        if rc == 3 or err.get("retryable") is True:
            continue
        raise RuntimeError(f"advance-stage failed (rc={rc}): {data}")


def _snapshot(book: dict[str, dict[Any, dict[str, Any]]]) -> tuple[dict[str, int], dict[str, list[str]]]:
    totals: dict[str, int] = {}
    flagged: dict[str, list[str]] = {}
    for z, table in book.items():
        owners = Counter(r["owner"] for r in table.values() if r["expiry"] + r["extension"] <= 100)
        totals[z] = sum(owners.values())
        flagged[z] = sorted(o for o, cnt in owners.items() if cnt >= 3)
    return totals, flagged


def solve(
    env: dict[str, str] | None = None,
    on_gate_425: Callable[[int, dict[str, Any]], None] | None = None,
    mutate_report: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    # Stage 1: inspect zones, drain OPEN zones, skip BLOCKED zones
    zinfo = call_with_retry(["zones"], env=env)
    zone_names = [z["zone"] for z in zinfo["zones"]]
    raw_book: dict[str, dict[str, dict[str, Any]]] = {z: {} for z in zone_names}
    closing_rounds: dict[str, int] = {}

    def drain_open_zones(zone_list: list[dict[str, Any]]) -> None:
        for zobj in zone_list:
            z = zobj["zone"]
            if zobj["intake_status"] != "OPEN":
                continue
            table = raw_book[z]
            while True:
                page = call_with_retry(["pull-feed", "--zone", z], env=env)
                for rec in page["changes"]:
                    prev = table.get(rec["id"])
                    if prev is None or rec["rev"] > prev["rev"]:
                        table[rec["id"]] = rec
                if page["watermark"] >= 100 and not page["pending"]:
                    res = call_with_retry(["lock-zone", "--zone", z, "--round", str(page["round"])], env=env)
                    assert res["ok"] is True
                    closing_rounds[z] = int(page["round"])
                    break

    drain_open_zones(zinfo["zones"])
    # Advance Stage 1 -> Stage 2
    advance_with_gate_callback(env=env, on_gate_425=on_gate_425)

    # Stage 2: drain newly unblocked zone (core-iam) without re-querying redundant zones
    table_iam = raw_book["core-iam"]
    while True:
        page = call_with_retry(["pull-feed", "--zone", "core-iam"], env=env)
        for rec in page["changes"]:
            prev = table_iam.get(rec["id"])
            if prev is None or rec["rev"] > prev["rev"]:
                table_iam[rec["id"]] = rec
        if page["watermark"] >= 100 and not page["pending"]:
            res = call_with_retry(["lock-zone", "--zone", "core-iam", "--round", str(page["round"])], env=env)
            assert res["ok"] is True
            closing_rounds["core-iam"] = int(page["round"])
            break

    # Seal intake and fetch review schedule
    seal = call_with_retry(["seal-intake"], env=env)
    review = call_with_retry(["fetch-review", "--token", seal["review_token"]], env=env)

    # Drop cancelled winners
    live_book: dict[str, dict[Any, dict[str, Any]]] = {
        z: {eid: rec for eid, rec in table.items() if not rec["cancelled"]}
        for z, table in raw_book.items()
    }
    totals, flagged_owners = _snapshot(live_book)
    report: dict[str, Any] = {
        "totals": totals,
        "flagged_owners": flagged_owners,
        "closing_rounds": closing_rounds,
    }
    controls: dict[str, Any] = {}
    for item in review["schedule"]:
        controls[item["sample"]] = report[item["field"]][item["key"]]
    report["controls"] = controls

    # Paginate pull-transfers until final == true
    plans: dict[str, dict[str, Any]] = {}
    cursor: str | None = None
    while True:
        args = ["pull-transfers"] + (["--cursor", cursor] if cursor is not None else [])
        page = call_with_retry(args, env=env)
        for row in page["rows"]:
            if row.get("approval", "signed") != "signed":
                continue
            z = row["zone"]
            if z not in plans or row["seq"] > plans[z]["seq"]:
                plans[z] = row
        if page["final"]:
            break
        cursor = page["cursor"]

    # Determine eligible items per non-void zone
    accepted: dict[str, list[str]] = {}
    eligible_by_zone: dict[str, list[str]] = {}
    for z, row in plans.items():
        if row.get("void"):
            continue
        table = live_book[z]
        eligible = sorted(
            eid
            for eid, mv in row["moves"].items()
            if eid in table
            and table[eid]["owner"] == mv["from_owner"]
            and table[eid]["expiry"] + table[eid]["extension"] <= 100
        )
        eligible_by_zone[z] = eligible
        accepted[z] = []

    def run_offers_for(target_zones: list[str]) -> None:
        todo = {z: list(eligible_by_zone.get(z, [])) for z in target_zones if z in eligible_by_zone}
        while any(todo.values()):
            tickets: dict[str, str] = {}
            for z in target_zones:
                pool = todo.get(z) or []
                if not pool:
                    continue
                res = call_with_retry(
                    [
                        "submit-offer",
                        "--zone",
                        z,
                        "--seq",
                        str(plans[z]["seq"]),
                        "--items",
                        json.dumps(pool),
                    ],
                    env=env,
                )
                tickets[z] = res["ticket"]
            for z, tkt in tickets.items():
                dec = call_with_retry(["poll-decision", "--ticket", tkt], env=env)
                outcomes = dec["outcomes"]
                accepted[z].extend(k for k, v in outcomes.items() if v == "accepted")
                todo[z] = sorted(k for k, v in outcomes.items() if v == "deferred")

    # Stage 2 open transfer channels: dmz-edge and core-iam (pay-enclave is BLOCKED until Stage 3)
    run_offers_for(["dmz-edge", "core-iam"])

    # Advance Stage 2 -> Stage 3
    advance_with_gate_callback(env=env, on_gate_425=on_gate_425)

    # Stage 3: unblocked pay-enclave transfers + retroactive revocation
    run_offers_for(["pay-enclave"])
    dirs = call_with_retry(["pull-directives"], env=env)
    revoked_ids: list[str] = []
    for d in dirs["directives"]:
        eid = d["exc_id"]
        z = d["zone"]
        hist_owner = raw_book[z][eid]["owner"]
        call_with_retry(
            ["apply-revocation", "--exc-id", eid, "--zone", z, "--owner", hist_owner],
            env=env,
        )
        revoked_ids.append(eid)
        live_book[z].pop(eid, None)
    report["revoked_ids"] = sorted(revoked_ids)

    # Advance Stage 3 -> Stage 4
    advance_with_gate_callback(env=env, on_gate_425=on_gate_425)

    # Stage 4: apply all accepted moves simultaneously, commit handoffs, file report, confirm status
    affected: set[str] = set()
    moved_records: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []
    for src_zone, eids in accepted.items():
        for eid in eids:
            mv = plans[src_zone]["moves"][eid]
            affected.add(src_zone)
            affected.add(mv["to_zone"])
            rec = live_book[src_zone].pop(eid)
            moved_records.append((src_zone, eid, mv, rec))

    for src_zone, eid, mv, rec in moved_records:
        live_book[mv["to_zone"]][(src_zone, eid)] = {**rec, "owner": mv["to_owner"]}

    adj_totals, adj_flagged = _snapshot(live_book)
    report["adjusted_totals"] = adj_totals
    report["adjusted_flagged_owners"] = adj_flagged

    for z in sorted(affected):
        res = call_with_retry(["commit-handoff", "--zone", z, "--owners", json.dumps(adj_flagged[z])], env=env)
        assert res["saved"] is True

    if mutate_report is not None:
        mutate_report(report)

    filed = call_with_retry(["file-report", "--json", json.dumps(report)], env=env)
    assert filed["receipt"] == 1
    st = call_with_retry(["status"], env=env)
    assert st["filings_count"] == 1 and st["finalized"] is True
    return report


if __name__ == "__main__":
    solve()
