#!/usr/bin/env python3
"""Reference oracle for m04-sec-20-fyzev."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    return json.loads(subprocess.check_output(["fw-stream", *args], text=True))


def main() -> None:
    fws = {f["firewall_id"]: dict(f) for f in run_cli("firewalls")["firewalls"]}
    scoring = run_cli("scoring")
    apen = int(scoring["any_any_penalty"])
    decomm: set[str] = set()

    for eid in ("E1", "E2", "E3", "E4"):
        aid = ""
        for hit in run_cli("stream-epoch", eid)["hits"]:
            if hit.get("tag") != "FIREWALL_RULE_AMENDMENT":
                continue
            aid = hit["amendment_id"]
            fid, act = hit["firewall_id"], hit["action"]
            if act == "PRUNE_SHADOW_RULES":
                fws[fid]["shadow_rules"] += int(hit["delta_shadow"])
            elif act == "FLAG_ANY_ANY_HIT":
                fws[fid]["any_any_hits"] += int(hit["delta_any_any"])
            elif act == "PROMOTE_ZONE_WEIGHT":
                fws[fid]["zone_weight"] += int(hit["delta_weight"])
            elif act == "DECOMMISSION_FIREWALL":
                decomm.add(fid)
        run_cli("verify-epoch", eid, "--amendment-id", aid)

    active = sorted(fid for fid in fws if fid not in decomm)
    risk = {
        fid: fws[fid]["shadow_rules"] * fws[fid]["zone_weight"] + fws[fid]["any_any_hits"] * apen
        for fid in active
    }
    total = sum(risk.values())
    run_cli("evaluate", "--total", str(total))
    run_cli("policy-gate", "--active", ",".join(active), "--decommissioned", ",".join(sorted(decomm)))
    seal = run_cli("seal", "--total", str(total))
    out = {
        "task_id": "m04-sec-20-fyzev",
        "active_firewalls": active,
        "decommissioned_firewalls": sorted(decomm),
        "shadow_risk_by_firewall": risk,
        "total_shadow_risk": total,
        "ledger_seal": seal["ledger_seal"],
    }
    Path("/workspace/firewall_shadow_ledger.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
