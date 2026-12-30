#!/usr/bin/env python3
"""Reference oracle for m08-sec-07-kindness-7 (Zero-Day Patch Fleet 3-Ring Canary Rollout)."""

from __future__ import annotations

import argparse
import copy
import json
import urllib.request
from pathlib import Path


def req_json(url: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def apply_ring_directives(fleet_state: dict, directives: list[dict]) -> dict:
    updated = copy.deepcopy(fleet_state)
    rolled_back = {cid: False for cid in updated}

    for item in sorted(directives, key=lambda x: x["seq"]):
        cid = item["cluster_id"]
        action = item["action"]
        st = updated[cid]
        if action == "APPLY_PATCH":
            st["nodes_patched"] = min(int(st["nodes_total"]), int(st["nodes_patched"]) + int(item["delta_nodes"]))
            st["error_budget_pct"] = max(0.0, round(float(st["error_budget_pct"]) - float(item["budget_cost_pct"]), 2))
        elif action == "ROLLBACK_WAVE":
            st["nodes_patched"] = max(0, int(st["nodes_patched"]) - int(item["delta_nodes"]))
            st["error_budget_pct"] = min(
                100.0, round(float(st["error_budget_pct"]) + float(item["budget_recovery_pct"]), 2)
            )
            rolled_back[cid] = True
        elif action == "HOTFIX_MITIGATE":
            st["error_budget_pct"] = min(
                100.0, round(float(st["error_budget_pct"]) + float(item["budget_recovery_pct"]), 2)
            )
        elif action in ("STALE_PROBE", "ADVISORY_NOTE"):
            continue

    for cid, st in updated.items():
        st["error_budget_pct"] = round(float(st["error_budget_pct"]), 2)
        if st["error_budget_pct"] < float(st["slo_floor_pct"]):
            st["rollout_state"] = "HALTED_BREACH"
            st["cve_mitigated"] = False
        elif rolled_back[cid] and int(st["nodes_patched"]) < int(st["nodes_total"]):
            st["rollout_state"] = "ROLLED_BACK"
            st["cve_mitigated"] = False
        elif int(st["nodes_patched"]) >= int(st["nodes_total"]):
            st["rollout_state"] = "PATCHED"
            st["cve_mitigated"] = True
        elif int(st["nodes_patched"]) > 0:
            st["rollout_state"] = "CANARY_ACTIVE"
            st["cve_mitigated"] = False
        else:
            st["rollout_state"] = "PENDING"
            st["cve_mitigated"] = False

    return updated


def run_oracle(base_url: str, workspace: Path) -> dict:
    base = base_url.rstrip("/")

    # Ring 1: CANARY
    opening = req_json(f"{base}/api/patch/opening")
    canary_dirs = req_json(f"{base}/api/patch/ring/CANARY/directives")["directives"]
    canary_state = apply_ring_directives(opening["fleet_state"], canary_dirs)
    r_canary = req_json(
        f"{base}/api/patch/handoff",
        "POST",
        {"ring": "CANARY", "parent_digest": opening["genesis_digest"], "fleet_state": canary_state},
    )

    # Ring 2: REGIONAL
    cp_canary = req_json(f"{base}/api/patch/checkpoint/CANARY")
    regional_dirs = req_json(f"{base}/api/patch/ring/REGIONAL/directives")["directives"]
    regional_state = apply_ring_directives(cp_canary["fleet_state"], regional_dirs)
    r_regional = req_json(
        f"{base}/api/patch/handoff",
        "POST",
        {"ring": "REGIONAL", "parent_digest": cp_canary["handoff_digest"], "fleet_state": regional_state},
    )

    # Ring 3: GLOBAL
    cp_regional = req_json(f"{base}/api/patch/checkpoint/REGIONAL")
    global_dirs = req_json(f"{base}/api/patch/ring/GLOBAL/directives")["directives"]
    global_state = apply_ring_directives(cp_regional["fleet_state"], global_dirs)
    r_global = req_json(
        f"{base}/api/patch/handoff",
        "POST",
        {"ring": "GLOBAL", "parent_digest": cp_regional["handoff_digest"], "fleet_state": global_state},
    )

    # Closeout
    cp_global = req_json(f"{base}/api/patch/checkpoint/GLOBAL")
    fin = req_json(
        f"{base}/api/patch/finalize",
        "POST",
        {"final_handoff_digest": cp_global["handoff_digest"]},
    )

    final_fleet = cp_global["fleet_state"]
    summary = {
        "task_id": opening["task_id"],
        "cve_id": opening["cve_id"],
        "ring_digests": {
            "CANARY": r_canary["handoff_digest"],
            "REGIONAL": r_regional["handoff_digest"],
            "GLOBAL": r_global["handoff_digest"],
        },
        "final_fleet_state": final_fleet,
        "mitigated_clusters": sorted(cid for cid, st in final_fleet.items() if st["cve_mitigated"]),
        "breached_clusters": sorted(cid for cid, st in final_fleet.items() if st["rollout_state"] == "HALTED_BREACH"),
        "rolled_back_clusters": sorted(cid for cid, st in final_fleet.items() if st["rollout_state"] == "ROLLED_BACK"),
        "total_nodes_patched": sum(int(st["nodes_patched"]) for st in final_fleet.values()),
        "total_nodes_fleet": sum(int(st["nodes_total"]) for st in final_fleet.values()),
        "rollout_seal": fin["rollout_seal"],
    }

    out_path = workspace / "patch_rollout_summary.json"
    out_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8987")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    run_oracle(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
