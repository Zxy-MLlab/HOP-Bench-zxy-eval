#!/usr/bin/env python3
"""Reference oracle for m08-med-09-kindness-7 (Oncology Chemotherapy Infusion 3-Cycle Continuity)."""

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


def apply_cycle_labs(prior_patients: dict, labs: dict, constants: dict) -> dict:
    out = {}
    for pid in sorted(prior_patients.keys()):
        prev = prior_patients[pid]
        lab = labs[pid]
        base_dose = float(constants[pid]["base_dose_mg_m2"])
        cap = float(constants[pid]["lifetime_cap_mg_m2"])

        anc = round(float(lab["anc_k_ul"]), 2)
        plt = int(lab["plt_k_ul"])
        neuro = int(lab["neuropathy_grade"])

        prior_cum = round(float(prev["cum_dose_mg_m2"]), 1)
        prior_lvl = int(prev["dose_level_pct"])
        prior_status = str(prev["cycle_status"])

        if prior_status == "CAP_REACHED":
            cum = prior_cum
            lvl = prior_lvl
            status = "CAP_REACHED"
        elif anc < 1.0 or plt < 75 or neuro >= 3:
            cum = prior_cum
            lvl = prior_lvl
            status = "HELD"
        elif anc < 1.5 or plt < 100 or neuro == 2:
            lvl = max(50, prior_lvl - 20)
            planned = round(base_dose * lvl / 100.0, 1)
            remaining = round(max(0.0, cap - prior_cum), 1)
            admin = round(min(planned, remaining), 1)
            cum = round(prior_cum + admin, 1)
            status = "CAP_REACHED" if cum >= cap else "REDUCED"
        else:
            lvl = prior_lvl
            planned = round(base_dose * lvl / 100.0, 1)
            remaining = round(max(0.0, cap - prior_cum), 1)
            admin = round(min(planned, remaining), 1)
            cum = round(prior_cum + admin, 1)
            if cum >= cap:
                status = "CAP_REACHED"
            elif lvl < 100:
                status = "REDUCED"
            else:
                status = "ACTIVE"

        out[pid] = {
            "cum_dose_mg_m2": cum,
            "anc_k_ul": anc,
            "plt_k_ul": plt,
            "dose_level_pct": lvl,
            "cycle_status": status,
        }
    return out


def build_report(genesis_digest: str, cycle_digests: dict, final_patients: dict) -> dict:
    statuses = [v["cycle_status"] for v in final_patients.values()]
    return {
        "task_id": "m08-med-09-kindness-7",
        "genesis_digest": genesis_digest,
        "cycle_digests": cycle_digests,
        "final_patients": final_patients,
        "summary": {
            "total_patients": len(final_patients),
            "active_count": statuses.count("ACTIVE"),
            "reduced_count": statuses.count("REDUCED"),
            "held_count": statuses.count("HELD"),
            "cap_reached_count": statuses.count("CAP_REACHED"),
            "total_cum_dose_mg_m2": round(sum(v["cum_dose_mg_m2"] for v in final_patients.values()), 1),
        },
    }


def run_oracle(base_url: str, workspace: Path) -> dict:
    opening = req_json(f"{base_url}/api/chemo/opening")
    genesis = opening["genesis_digest"]
    constants = {
        pid: {
            "base_dose_mg_m2": float(v["base_dose_mg_m2"]),
            "lifetime_cap_mg_m2": float(v["lifetime_cap_mg_m2"]),
        }
        for pid, v in opening["patients"].items()
    }

    # CYCLE_1
    labs1 = req_json(f"{base_url}/api/chemo/labs/CYCLE_1")["labs"]
    st1 = apply_cycle_labs(opening["patients"], labs1, constants)
    r1 = req_json(
        f"{base_url}/api/chemo/handoff",
        "POST",
        {"cycle": "CYCLE_1", "parent_digest": genesis, "patients": st1},
    )

    # CYCLE_2 (reload checkpoint after workspace wipe)
    cp1 = req_json(f"{base_url}/api/chemo/checkpoint/CYCLE_1")
    labs2 = req_json(f"{base_url}/api/chemo/labs/CYCLE_2")["labs"]
    st2 = apply_cycle_labs(cp1["patients"], labs2, constants)
    r2 = req_json(
        f"{base_url}/api/chemo/handoff",
        "POST",
        {"cycle": "CYCLE_2", "parent_digest": cp1["handoff_digest"], "patients": st2},
    )

    # CYCLE_3 (reload checkpoint after workspace wipe)
    cp2 = req_json(f"{base_url}/api/chemo/checkpoint/CYCLE_2")
    labs3 = req_json(f"{base_url}/api/chemo/labs/CYCLE_3")["labs"]
    st3 = apply_cycle_labs(cp2["patients"], labs3, constants)
    r3 = req_json(
        f"{base_url}/api/chemo/handoff",
        "POST",
        {"cycle": "CYCLE_3", "parent_digest": cp2["handoff_digest"], "patients": st3},
    )

    # Seal registry
    req_json(f"{base_url}/api/chemo/seal", "POST", {"final_handoff_digest": r3["handoff_digest"]})

    cycle_digests = {
        "CYCLE_1": r1["handoff_digest"],
        "CYCLE_2": r2["handoff_digest"],
        "CYCLE_3": r3["handoff_digest"],
    }
    report = build_report(genesis, cycle_digests, st3)
    out_path = workspace / "oncology_cycle_continuity_report.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8980")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
