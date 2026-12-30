#!/usr/bin/env python3
"""Reference oracle for m04-sec-11-lh."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    return json.loads(subprocess.check_output(["egr-stream", *args], text=True))


def main() -> None:
    base = run_cli("baseline")
    wpen = int(base["wildcard_penalty"])
    zones = {z["zone_id"]: dict(z) for z in base["zones"]}
    decomm: set[str] = set()

    for eid in ("E1", "E2", "E3", "E4"):
        cid = ""
        for fl in run_cli("stream-epoch", eid)["flows"]:
            if fl.get("tag") != "EGRESS_POLICY_CHANGE":
                continue
            cid = fl["change_id"]
            zid, act = fl["zone_id"], fl["action"]
            if act == "RESTRICT_CIDR":
                zones[zid]["open_cidrs"] += int(fl["delta_cidrs"])
            elif act == "ADD_WILDCARD_EXCEPTION":
                zones[zid]["wildcard_rules"] += int(fl["delta_wildcards"])
            elif act == "ELEVATE_CRITICALITY":
                zones[zid]["zone_criticality"] += int(fl["delta_criticality"])
            elif act == "ZONE_DECOMMISSIONED":
                decomm.add(zid)
        run_cli("verify-epoch", eid, "--change-id", cid)

    active = sorted(zid for zid in zones if zid not in decomm)
    risk = {
        zid: zones[zid]["open_cidrs"] * zones[zid]["zone_criticality"] + zones[zid]["wildcard_rules"] * wpen
        for zid in active
    }
    total = sum(risk.values())
    run_cli("check-quotas", "--total", str(total))
    res = run_cli("commit-audit", "--total", str(total), "--zones", ",".join(active))
    out = {
        "task_id": "m04-sec-11-lh",
        "active_zones": active,
        "decommissioned_zones": sorted(decomm),
        "egress_risk_by_zone": risk,
        "total_egress_risk": total,
        "commit_seal": res["commit_seal"],
    }
    Path("/workspace/egress_perimeter_audit.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
