#!/usr/bin/env python3
"""Reference oracle solver for m08-sec-03-kindness-7."""

import argparse
import json
import urllib.request
from pathlib import Path


def http_json(base_url: str, path: str, method: str = "GET", payload: dict | None = None) -> dict:
    url = f"{base_url.rstrip('/')}{path}"
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def apply_wave_directives(prev_subnets: dict, directives: dict) -> dict:
    updated = {}
    for sid in sorted(prev_subnets.keys()):
        p = prev_subnets[sid]
        d = directives[sid]
        infected = int(p["infected_hosts"]) - int(d["quarantine_delta"]) - int(d["direct_clean_delta"])
        quarantined = int(p["quarantined_hosts"]) + int(d["quarantine_delta"]) - int(d["reimage_delta"])
        clean = int(p["clean_hosts"]) + int(d["reimage_delta"]) + int(d["direct_clean_delta"])
        risk = round(max(0.0, min(100.0, float(p["ransom_risk_score"]) + float(d["risk_delta"]))), 1)
        if infected > 0 or risk >= 60.0:
            status = "CRITICAL"
        elif quarantined > 0 or risk >= 25.0:
            status = "CONTAINED"
        else:
            status = "CLEARED"
        updated[sid] = {
            "region": p["region"],
            "cidr": p["cidr"],
            "tier": int(p["tier"]),
            "infected_hosts": infected,
            "quarantined_hosts": quarantined,
            "clean_hosts": clean,
            "egress_mode": str(d["new_egress_mode"]),
            "ransom_risk_score": risk,
            "containment_status": status,
        }
    return updated


def build_report(incident_id: str, genesis_digest: str, wave_digests: dict, final_subnets: dict) -> dict:
    cleared = sorted(sid for sid, s in final_subnets.items() if s["containment_status"] == "CLEARED")
    contained = sorted(sid for sid, s in final_subnets.items() if s["containment_status"] == "CONTAINED")
    critical = sorted(sid for sid, s in final_subnets.items() if s["containment_status"] == "CRITICAL")
    mean_risk = round(
        sum(s["ransom_risk_score"] for s in final_subnets.values()) / len(final_subnets),
        2,
    )
    return {
        "task_id": "m08-sec-03-kindness-7",
        "incident_id": incident_id,
        "genesis_digest": genesis_digest,
        "wave_digests": wave_digests,
        "final_subnets": final_subnets,
        "summary": {
            "total_infected_remaining": sum(s["infected_hosts"] for s in final_subnets.values()),
            "total_quarantined_remaining": sum(s["quarantined_hosts"] for s in final_subnets.values()),
            "total_clean_hosts": sum(s["clean_hosts"] for s in final_subnets.values()),
            "cleared_subnets": cleared,
            "contained_subnets": contained,
            "critical_subnets": critical,
            "mean_ransom_risk_score": mean_risk,
        },
    }


def solve(base_url: str, workspace: Path) -> None:
    opening = http_json(base_url, "/api/wave/opening")
    incident_id = opening["incident_id"]
    genesis_digest = opening["genesis_digest"]

    # Wave 1: ISOLATE
    iso_dir = http_json(base_url, "/api/wave/directives/ISOLATE")["directives"]
    iso_subnets = apply_wave_directives(opening["subnets"], iso_dir)
    http_json(
        base_url,
        "/api/wave/rollover",
        method="POST",
        payload={"wave": "ISOLATE", "parent_digest": genesis_digest, "subnets": iso_subnets},
    )

    # Wave 2: ERADICATE
    iso_cp = http_json(base_url, "/api/wave/checkpoint/ISOLATE")
    era_dir = http_json(base_url, "/api/wave/directives/ERADICATE")["directives"]
    era_subnets = apply_wave_directives(iso_cp["subnets"], era_dir)
    http_json(
        base_url,
        "/api/wave/rollover",
        method="POST",
        payload={"wave": "ERADICATE", "parent_digest": iso_cp["rollover_digest"], "subnets": era_subnets},
    )

    # Wave 3: RECOVER
    era_cp = http_json(base_url, "/api/wave/checkpoint/ERADICATE")
    rec_dir = http_json(base_url, "/api/wave/directives/RECOVER")["directives"]
    rec_subnets = apply_wave_directives(era_cp["subnets"], rec_dir)
    http_json(
        base_url,
        "/api/wave/rollover",
        method="POST",
        payload={"wave": "RECOVER", "parent_digest": era_cp["rollover_digest"], "subnets": rec_subnets},
    )

    # Verify RECOVER checkpoint and seal
    rec_cp = http_json(base_url, "/api/wave/checkpoint/RECOVER")
    seal_res = http_json(
        base_url,
        "/api/wave/seal",
        method="POST",
        payload={"final_digest": rec_cp["rollover_digest"]},
    )

    report = build_report(incident_id, genesis_digest, seal_res["wave_digests"], rec_cp["subnets"])
    out_path = workspace / "ransomware_containment_rollover_report.json"
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8985")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    solve(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
