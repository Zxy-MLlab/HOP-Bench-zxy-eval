#!/usr/bin/env python3
"""Reference oracle for m08-med-17-realxuzijun (Dialysis Unit Fluid-Balance 3-Shift Roster)."""

import argparse
import json
import urllib.request
from pathlib import Path


def req_json(url: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def apply_shift_prescriptions(prior_chairs: dict, prescriptions: dict, max_uf_rates: dict) -> dict:
    out = {}
    for cid in sorted(prior_chairs.keys()):
        prev = prior_chairs[cid]
        rx = prescriptions[cid]
        max_rate = int(max_uf_rates[cid])
        prescribed = int(rx["prescribed_uf_ml"])
        hours = float(rx["session_hours"])
        bolus = int(rx["saline_bolus_ml"])
        nadir_sbp = int(rx["nadir_sbp_mmhg"])

        eff_rate = prescribed / hours
        if nadir_sbp < 85 or eff_rate > max_rate:
            actual_uf = int(round(prescribed * 0.6))
            shift_status = "UF_HALTED"
        elif nadir_sbp < 95 or bolus >= 250:
            actual_uf = prescribed
            shift_status = "IDH_CAUTION"
        else:
            actual_uf = prescribed
            shift_status = "NOMINAL"

        if str(prev["chair_status"]) == "UF_HALTED" and shift_status == "NOMINAL":
            chair_status = "IDH_CAUTION"
        else:
            chair_status = shift_status

        cum_uf = int(prev["cum_uf_removed_ml"]) + actual_uf
        cum_bolus = int(prev["cum_saline_bolus_ml"]) + bolus
        net_fluid = cum_uf - cum_bolus
        min_sbp = min(int(prev["min_sbp_mmhg"]), nadir_sbp)

        out[cid] = {
            "cum_uf_removed_ml": cum_uf,
            "cum_saline_bolus_ml": cum_bolus,
            "net_fluid_removed_ml": net_fluid,
            "min_sbp_mmhg": min_sbp,
            "chair_status": chair_status,
        }
    return out


def build_report(genesis_digest: str, shift_digests: dict, final_chairs: dict) -> dict:
    statuses = [v["chair_status"] for v in final_chairs.values()]
    return {
        "task_id": "m08-med-17-realxuzijun",
        "genesis_digest": genesis_digest,
        "shift_digests": shift_digests,
        "final_chairs": final_chairs,
        "summary": {
            "total_chairs": len(final_chairs),
            "nominal_count": statuses.count("NOMINAL"),
            "idh_caution_count": statuses.count("IDH_CAUTION"),
            "uf_halted_count": statuses.count("UF_HALTED"),
            "total_net_fluid_removed_ml": sum(v["net_fluid_removed_ml"] for v in final_chairs.values()),
            "lowest_sbp_mmhg": min(v["min_sbp_mmhg"] for v in final_chairs.values()),
        },
    }


def run_oracle(base_url: str, workspace: Path) -> dict:
    opening = req_json(f"{base_url}/api/dialysis/opening")
    genesis = opening["genesis_digest"]
    max_uf = {cid: int(v["max_uf_rate_ml_hr"]) for cid, v in opening["chairs"].items()}

    # AM_DIALYSIS
    rx1 = req_json(f"{base_url}/api/dialysis/shifts/AM_DIALYSIS")["prescriptions"]
    st1 = apply_shift_prescriptions(opening["chairs"], rx1, max_uf)
    r1 = req_json(
        f"{base_url}/api/dialysis/handoff",
        "POST",
        {"shift": "AM_DIALYSIS", "parent_digest": genesis, "chairs": st1},
    )

    # PM_DIALYSIS (reload AM checkpoint BEFORE fetching PM prescriptions)
    cp1 = req_json(f"{base_url}/api/dialysis/checkpoint/AM_DIALYSIS")
    rx2 = req_json(f"{base_url}/api/dialysis/shifts/PM_DIALYSIS")["prescriptions"]
    st2 = apply_shift_prescriptions(cp1["chairs"], rx2, max_uf)
    r2 = req_json(
        f"{base_url}/api/dialysis/handoff",
        "POST",
        {"shift": "PM_DIALYSIS", "parent_digest": cp1["handoff_digest"], "chairs": st2},
    )

    # NOCTURNAL (reload PM checkpoint BEFORE fetching NOCTURNAL prescriptions)
    cp2 = req_json(f"{base_url}/api/dialysis/checkpoint/PM_DIALYSIS")
    rx3 = req_json(f"{base_url}/api/dialysis/shifts/NOCTURNAL")["prescriptions"]
    st3 = apply_shift_prescriptions(cp2["chairs"], rx3, max_uf)
    r3 = req_json(
        f"{base_url}/api/dialysis/handoff",
        "POST",
        {"shift": "NOCTURNAL", "parent_digest": cp2["handoff_digest"], "chairs": st3},
    )

    # Archive day
    req_json(f"{base_url}/api/dialysis/archive", "POST", {"final_handoff_digest": r3["handoff_digest"]})

    shift_digests = {
        "AM_DIALYSIS": r1["handoff_digest"],
        "PM_DIALYSIS": r2["handoff_digest"],
        "NOCTURNAL": r3["handoff_digest"],
    }
    report = build_report(genesis, shift_digests, st3)
    out_path = workspace / "dialysis_fluid_roster_report.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8982")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
