#!/usr/bin/env python3
"""Reference oracle for m08-med-04-kindness-7 (Organ Transplant Cold-Ischemia 3-Team Handoff)."""

import argparse
import json
import urllib.request
from pathlib import Path


def req_json(url: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def apply_team_events(prev_allocs: dict, events: dict, max_cit: dict) -> dict:
    updated = {}
    for oid in sorted(prev_allocs.keys()):
        st = prev_allocs[oid]
        ev = events[oid]
        cit_min = int(st["cit_min"]) + int(ev["cit_delta_min"])
        temp_c = round(float(st["temp_c"]) + float(ev["temp_delta_c"]), 1)
        thermal_penalty = 5 if temp_c > 6.0 else 0
        viability = max(
            0,
            min(
                100,
                int(st["viability"])
                - int(ev["viability_penalty"])
                + int(ev["intervention_bonus"])
                - thermal_penalty,
            ),
        )
        if cit_min > max_cit[oid]:
            status = "CIT_EXCEEDED"
        elif viability < 65:
            status = "VIABILITY_HOLD"
        else:
            status = "CLEARED"
        updated[oid] = {
            "cit_min": cit_min,
            "temp_c": temp_c,
            "viability": viability,
            "status": status,
        }
    return updated


def run_oracle(base_url: str, workspace: Path) -> dict:
    base = base_url.rstrip("/")

    # Team 1: PROCUREMENT
    opening = req_json(f"{base}/api/transplant/opening")
    genesis_digest = opening["genesis_digest"]
    open_allocs = opening["allocations"]
    max_cit = {oid: int(info["max_cit_min"]) for oid, info in open_allocs.items()}

    proc_events = req_json(f"{base}/api/transplant/events/PROCUREMENT")["events"]
    proc_state = apply_team_events(open_allocs, proc_events, max_cit)
    proc_res = req_json(
        f"{base}/api/transplant/handoff",
        method="POST",
        payload={
            "team": "PROCUREMENT",
            "parent_digest": genesis_digest,
            "allocations": proc_state,
        },
    )

    # Team 2: COLD_TRANSPORT (reload persisted PROCUREMENT checkpoint)
    proc_cp = req_json(f"{base}/api/transplant/checkpoint/PROCUREMENT")
    trans_events = req_json(f"{base}/api/transplant/events/COLD_TRANSPORT")["events"]
    trans_state = apply_team_events(proc_cp["allocations"], trans_events, max_cit)
    trans_res = req_json(
        f"{base}/api/transplant/handoff",
        method="POST",
        payload={
            "team": "COLD_TRANSPORT",
            "parent_digest": proc_cp["handoff_digest"],
            "allocations": trans_state,
        },
    )

    # Team 3: IMPLANT (reload persisted COLD_TRANSPORT checkpoint)
    trans_cp = req_json(f"{base}/api/transplant/checkpoint/COLD_TRANSPORT")
    imp_events = req_json(f"{base}/api/transplant/events/IMPLANT")["events"]
    imp_state = apply_team_events(trans_cp["allocations"], imp_events, max_cit)
    imp_res = req_json(
        f"{base}/api/transplant/handoff",
        method="POST",
        payload={
            "team": "IMPLANT",
            "parent_digest": trans_cp["handoff_digest"],
            "allocations": imp_state,
        },
    )

    # Finalize
    fin_res = req_json(
        f"{base}/api/transplant/finalize",
        method="POST",
        payload={"final_handoff_digest": imp_res["handoff_digest"]},
    )

    cleared_count = sum(1 for v in imp_state.values() if v["status"] == "CLEARED")
    cit_exceeded_count = sum(1 for v in imp_state.values() if v["status"] == "CIT_EXCEEDED")
    viability_hold_count = sum(1 for v in imp_state.values() if v["status"] == "VIABILITY_HOLD")
    total_cit_min = sum(v["cit_min"] for v in imp_state.values())
    mean_viability = round(sum(v["viability"] for v in imp_state.values()) / len(imp_state), 2)

    report = {
        "task_id": "m08-med-04-kindness-7",
        "teams_completed": ["PROCUREMENT", "COLD_TRANSPORT", "IMPLANT"],
        "chain_digests": fin_res["chain_digests"],
        "final_allocations": imp_state,
        "cleared_count": cleared_count,
        "cit_exceeded_count": cit_exceeded_count,
        "viability_hold_count": viability_hold_count,
        "total_cit_min": total_cit_min,
        "mean_viability": mean_viability,
    }

    workspace.mkdir(parents=True, exist_ok=True)
    out_path = workspace / "transplant_handoff_report.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8978")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
