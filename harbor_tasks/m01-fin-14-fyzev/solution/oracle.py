#!/usr/bin/env python3
"""Reference oracle for m01-fin-14-fyzev using the official grants-ctl CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

WORKSPACE = Path(os.environ.get("WORKSPACE", "/workspace"))
REPORT_PATH = WORKSPACE / "grants_settlement_report.json"
CLI_BIN = os.environ.get("GRANTS_CLI", "/usr/local/bin/grants-ctl")

AUDIT_RANK = {"A": 3, "B": 2, "C": 1}
TIER_POLLS = {"STANDARD": 3, "EXPEDITED": 2}


def run_cli(*args: str, allow_425: bool = False) -> tuple[int, dict[str, Any]]:
    cmd = [CLI_BIN, *args]
    if not os.access(CLI_BIN, os.X_OK):
        cmd = [sys.executable, "-I", CLI_BIN, *args]
    proc = subprocess.run(cmd, capture_output=True, text=True, env=os.environ.copy())
    if proc.returncode == 0:
        return 0, json.loads(proc.stdout)
    if allow_425 and proc.returncode == 25:
        return 25, json.loads(proc.stderr)
    raise RuntimeError(f"CLI failed ({proc.returncode}) for {args}: stdout={proc.stdout} stderr={proc.stderr}")


def parse_ratio(raw: str) -> tuple[int, int]:
    if "/" in raw:
        n, d = raw.split("/", 1)
        return int(n), int(d)
    if "." in raw:
        parts = raw.split(".", 1)
        scale = 10 ** len(parts[1])
        return int(parts[0]) * scale + int(parts[1]), scale
    return int(raw), 1


def calc_eligible(app: dict[str, Any], policy: dict[str, Any]) -> tuple[bool, int]:
    if AUDIT_RANK[app["audit_rating"]] < AUDIT_RANK[policy["min_audit_rating"]]:
        return False, 0
    s_num, s_den = parse_ratio(policy["sector_match_ratios"][app["sector"]])
    val = (int(app["private_pledge_usd"]) * s_num) // s_den
    if app["region"] == "CROSS_BORDER":
        c_num, c_den = parse_ratio(policy["cross_border_multiplier"])
        val = (val * c_num) // c_den
    return True, min(val, int(policy["per_grant_cap_usd"]))


def run_oracle() -> None:
    underwriting_ledger: dict[str, dict[str, Any]] = {}
    status_map: dict[str, str] = {}
    alloc_map: dict[str, int] = {}
    verified_ids: set[str] = set()
    round_end_totals: dict[str, int] = {}
    acked_directives: list[str] = []

    while True:
        _, pool = run_cli("pool")
        if pool["finalized"]:
            break
        rnd = int(pool["round"])
        _, policy = run_cli("policy")

        # 1. Acknowledge newly active directive FIRST
        dir_id = policy.get("directive_id")
        if dir_id and not policy.get("acknowledged"):
            run_cli("ack-directive", "--directive", dir_id)
            if dir_id not in acked_directives:
                acked_directives.append(dir_id)

        # 2. Fetch current wave intake and persist into cross-round underwriting ledger
        _, intake = run_cli("intake", "--round", str(rnd))
        for app in intake["applications"]:
            gid = app["grant_id"]
            if gid not in underwriting_ledger:
                underwriting_ledger[gid] = app
                status_map[gid] = "WAITLIST"
                alloc_map[gid] = 0

        # Sync live register statuses (e.g., Round 5 CLAWBACK_REQUIRED)
        _, reg = run_cli("register")
        for row in reg["grants"]:
            gid = row["grant_id"]
            status_map[gid] = row["status"]
            alloc_map[gid] = int(row["allocated_usd"])

        # 3. Reclaim compliance CLAWBACK_REQUIRED grants FIRST
        for gid in sorted(status_map):
            if status_map[gid] == "CLAWBACK_REQUIRED":
                run_cli("clawback", gid, "--reason", "COMPLIANCE_WITHDRAWN")
                status_map[gid] = "CLAWED_BACK"
                alloc_map[gid] = 0

        # 4. Retroactive policy compliance on previously allocated grants
        pol_ver = policy["policy_version"]
        for gid in sorted(underwriting_ledger):
            if status_map[gid] != "ALLOCATED":
                continue
            elig_ok, elig_usd = calc_eligible(underwriting_ledger[gid], policy)
            if not elig_ok:
                run_cli("clawback", gid, "--reason", "AUDIT_FLOOR_P2")
                status_map[gid] = "CLAWED_BACK"
                alloc_map[gid] = 0
            elif alloc_map[gid] > elig_usd:
                reason = "POLICY_P2_HAIRCUT" if pol_ver == "P2" else "POLICY_P3_CAP"
                run_cli("reduce", gid, "--new-amount", str(elig_usd), "--reason", reason)
                alloc_map[gid] = elig_usd
                if elig_usd == 0:
                    status_map[gid] = "WAITLIST"

        # 5. Explicitly reject ineligible waitlist applicants
        for gid in sorted(underwriting_ledger):
            if status_map[gid] != "WAITLIST":
                continue
            elig_ok, _ = calc_eligible(underwriting_ledger[gid], policy)
            if not elig_ok:
                run_cli("reject", gid, "--reason", "AUDIT_FLOOR_P2")
                status_map[gid] = "REJECTED"

        # 6. Strict descending-priority top-ups and allocations
        cap = int(pool["pool_cap_usd"])
        cur_alloc = sum(v for gid, v in alloc_map.items() if status_map[gid] == "ALLOCATED")
        rem = cap - cur_alloc

        candidates = sorted(
            underwriting_ledger.values(),
            key=lambda x: x["priority_score"],
            reverse=True,
        )
        for app in candidates:
            if rem <= 0:
                break
            gid = app["grant_id"]
            if status_map[gid] not in ("WAITLIST", "ALLOCATED"):
                continue
            elig_ok, elig_usd = calc_eligible(app, policy)
            if not elig_ok:
                continue
            need = elig_usd - alloc_map[gid]
            if need <= 0:
                continue

            if gid not in verified_ids:
                kyc_st = None
                req_polls = TIER_POLLS[app["kyc_tier"]]
                for _ in range(5):
                    _, kres = run_cli("kyc", gid)
                    kyc_st = kres["kyc_status"]
                    if kyc_st == "VERIFIED":
                        verified_ids.add(gid)
                        break
                    if kyc_st == "PENDING_KYC" and int(kres["attempt"]) >= req_polls:
                        run_cli("defer", gid, "--reason", "PERSISTENT_PENDING_KYC")
                        status_map[gid] = "DEFERRED"
                        break
                if kyc_st != "VERIFIED":
                    continue

            give = min(rem, need)
            run_cli("allocate", gid, "--amount", str(give))
            alloc_map[gid] += give
            status_map[gid] = "ALLOCATED"
            rem -= give
            cur_alloc += give

        round_end_totals[str(rnd)] = cur_alloc

        if pool["final_settlement_open"]:
            run_cli("finalize")
            break
        rc, _ = run_cli("advance", allow_425=True)
        if rc == 25:
            # Under host-gated stress testing, caller would pause turn; oracle stops here if gate held.
            return

    _, pool_f = run_cli("pool")
    _, reg_f = run_cli("register")
    allocated = {r["grant_id"]: int(r["allocated_usd"]) for r in reg_f["grants"] if int(r["allocated_usd"]) > 0}
    clawed = sorted(r["grant_id"] for r in reg_f["grants"] if r["status"] == "CLAWED_BACK")
    rejected = sorted(r["grant_id"] for r in reg_f["grants"] if r["status"] == "REJECTED")
    deferred = sorted(r["grant_id"] for r in reg_f["grants"] if r["status"] == "DEFERRED")
    _, pol_f = run_cli("policy")

    report = {
        "final_policy_version": pool_f["policy_version"],
        "acked_directives": sorted(pol_f.get("acked_directives", acked_directives)),
        "pool_cap_usd": int(pool_f["pool_cap_usd"]),
        "total_allocated_usd": sum(allocated.values()),
        "allocated_grants": dict(sorted(allocated.items())),
        "round_end_allocated_usd": dict(sorted(round_end_totals.items())),
        "clawed_back_grants": clawed,
        "rejected_grants": rejected,
        "deferred_grants": deferred,
    }
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run_oracle()
