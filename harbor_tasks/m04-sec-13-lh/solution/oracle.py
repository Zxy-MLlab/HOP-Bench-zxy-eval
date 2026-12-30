#!/usr/bin/env python3
"""Reference oracle for m04-sec-13-lh."""
from __future__ import annotations
import json
import subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    return json.loads(subprocess.check_output(["img-stream", *args], text=True))


def main() -> None:
    pol = run_cli("policy")
    lweight = int(pol["layer_weight"])
    repos = {r["repo_id"]: dict(r) for r in run_cli("repos")["repos"]}
    archived: set[str] = set()

    for sp in ("SP1", "SP2", "SP3", "SP4"):
        wid = ""
        for ev in run_cli("stream-sprint", sp)["events"]:
            if ev.get("tag") != "WAIVER_DIRECTIVE":
                continue
            wid = ev["waiver_id"]
            rid, act = ev["repo_id"], ev["action"]
            if act == "EXTEND_WAIVER":
                repos[rid]["waiver_days"] += int(ev["delta_days"])
            elif act == "PATCH_CRITICAL":
                repos[rid]["critical_cves"] += int(ev["delta_cves"])
            elif act == "ADD_UNPATCHED_LAYER":
                repos[rid]["unpatched_layers"] += int(ev["delta_layers"])
            elif act == "ARCHIVE_REPO":
                archived.add(rid)
        run_cli("ack-sprint", sp, "--waiver-id", wid)

    active = sorted(rid for rid in repos if rid not in archived)
    exposure = {
        rid: repos[rid]["critical_cves"] * repos[rid]["waiver_days"] + repos[rid]["unpatched_layers"] * lweight
        for rid in active
    }
    total = sum(exposure.values())
    run_cli("verify-waivers", "--total", str(total), "--active", ",".join(active))
    seal = run_cli("seal-audit", "--total", str(total))
    out = {
        "task_id": "m04-sec-13-lh",
        "active_repos": active,
        "archived_repos": sorted(archived),
        "exposure_by_repo": exposure,
        "total_waiver_exposure": total,
        "audit_seal": seal["audit_seal"],
    }
    Path("/workspace/container_waiver_audit.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
