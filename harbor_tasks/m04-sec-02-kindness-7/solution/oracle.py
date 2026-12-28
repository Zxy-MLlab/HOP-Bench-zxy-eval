#!/usr/bin/env python3
"""Reference oracle for m04-sec-02-kindness-7."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def run_cli(*args: str) -> dict:
    out = subprocess.check_output(["cve-archive", *args], text=True)
    return json.loads(out)


def main() -> None:
    svcs = {s["service_id"]: dict(s) for s in run_cli("list-assets")["services"]}
    decomm: set[str] = set()
    for bid in ("B1", "B2", "B3", "B4"):
        for rec in run_cli("stream", bid)["entries"]:
            if rec.get("tag") != "MANDATORY_ADVISORY":
                continue
            sid, act = rec["service_id"], rec["action"]
            if act in ("PATCH_REDUCE", "SEVERITY_UPGRADE"):
                svcs[sid]["weight"] += int(rec["delta_weight"])
            elif act == "SCALE_EXPOSURE":
                svcs[sid]["hosts"] += int(rec["delta_hosts"])
            elif act == "DECOMMISSIONED":
                decomm.add(sid)

    open_svcs = sorted(sid for sid in svcs if sid not in decomm)
    risk = {sid: svcs[sid]["hosts"] * svcs[sid]["weight"] for sid in open_svcs}
    total = sum(risk.values())
    att = run_cli("attest", "--total", str(total), "--open", ",".join(open_svcs))

    ledger = {
        "task_id": "m04-sec-02-kindness-7",
        "open_services": open_svcs,
        "decommissioned_services": sorted(decomm),
        "risk_by_service": risk,
        "total_risk_score": total,
        "seal": att["seal"],
    }
    Path("/workspace/cve_sla_ledger.json").write_text(json.dumps(ledger, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
