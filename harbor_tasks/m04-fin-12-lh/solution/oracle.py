#!/usr/bin/env python3
"""Reference oracle for m04-fin-12-lh."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def cli(*args: str) -> dict:
    out = subprocess.check_output(["/usr/local/bin/swf-stream", *args], text=True)
    return json.loads(out)


def main() -> None:
    mgrs = {m["manager_id"]: dict(m) for m in cli("managers")["managers"]}
    terminated: set[str] = set()

    for p in ("P1", "P2", "P3", "P4"):
        for rec in cli("period", p)["records"]:
            if rec.get("classification") != "SWF_BINDING_MFN":
                continue
            mid, d = rec["manager_id"], rec["directive"]
            if d == "MFN_STEPUP":
                mgrs[mid]["rebate_bps"] += int(rec["delta_bps"])
            elif d == "AUM_REDEMPTION":
                mgrs[mid]["aum_m"] += int(rec["delta_aum_m"])
            elif d == "MANDATE_TERMINATED":
                terminated.add(mid)
            elif d == "CLAWBACK_ASSESS":
                mgrs[mid]["clawback_usd"] += int(rec["clawback_usd"])

    eligible = sorted(mid for mid in mgrs if mid not in terminated)
    gross_by_mgr = {mid: mgrs[mid]["aum_m"] * mgrs[mid]["rebate_bps"] * 100 for mid in eligible}
    net_by_mgr = {mid: gross_by_mgr[mid] - mgrs[mid]["clawback_usd"] for mid in eligible}
    gross_total = sum(gross_by_mgr.values())
    net_total = sum(net_by_mgr.values())

    ver = cli("verify-hurdles", "--eligible", ",".join(eligible), "--gross-rebate-usd", str(gross_total))
    cert = cli("certify", "--ticket", ver["ticket"], "--net-rebate-usd", str(net_total))

    report = {
        "task_id": "m04-fin-12-lh",
        "eligible_managers": eligible,
        "terminated_managers": sorted(terminated),
        "net_rebate_by_manager_usd": net_by_mgr,
        "gross_rebate_usd": gross_total,
        "net_rebate_usd": net_total,
        "ticket": ver["ticket"],
        "seal": cert["seal"],
    }
    Path("/workspace/swf_fee_rebate_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
