#!/usr/bin/env python3
"""Reference oracle for m08-med-19-realxuzijun (Surgical Pathology Specimen Cold-Chain Continuity)."""

import argparse
import json
import urllib.request
from pathlib import Path

STATUS_ORDER = ("VALIDATED_PASS", "DEVIATION_REVIEW", "COMPROMISED_REJECT")


def classify_integrity(ischemia_min: int, fix_hr: float, excursions: int) -> str:
    if excursions >= 2 or ischemia_min > 60:
        return "COMPROMISED_REJECT"
    if excursions == 1 or fix_hr < 6.0 or fix_hr > 72.0:
        return "DEVIATION_REVIEW"
    return "VALIDATED_PASS"


def apply_station_events(prev_cassettes: dict, events: dict) -> dict:
    updated = {}
    for cid in sorted(prev_cassettes.keys()):
        st = prev_cassettes[cid]
        ev = events[cid]
        ischemia = int(st["cold_ischemia_min"]) + int(ev["added_ischemia_min"])
        fix_hr = round(float(st["formalin_fix_hr"]) + float(ev["added_fixation_hr"]), 1)
        temp_c = round(float(ev["station_temp_c"]), 1)
        out_of_band = (temp_c < float(ev["temp_min_c"])) or (temp_c > float(ev["temp_max_c"]))
        excursions = int(st["excursion_events"]) + (1 if out_of_band else 0) + (1 if bool(ev["reagent_deviation"]) else 0)
        status = classify_integrity(ischemia, fix_hr, excursions)
        updated[cid] = {
            "cold_ischemia_min": ischemia,
            "formalin_fix_hr": fix_hr,
            "chamber_temp_c": temp_c,
            "excursion_events": excursions,
            "integrity_status": status,
        }
    return updated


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


def build_signout_manifest(genesis_digest: str, station_digests: dict, final_cassettes: dict) -> dict:
    counts = {k: 0 for k in STATUS_ORDER}
    rejected = []
    max_ischemia = 0
    for cid in sorted(final_cassettes.keys()):
        entry = final_cassettes[cid]
        counts[entry["integrity_status"]] += 1
        if entry["integrity_status"] == "COMPROMISED_REJECT":
            rejected.append(cid)
        if entry["cold_ischemia_min"] > max_ischemia:
            max_ischemia = entry["cold_ischemia_min"]
    return {
        "task_id": "m08-med-19-realxuzijun",
        "genesis_digest": genesis_digest,
        "station_digests": station_digests,
        "final_cassettes": final_cassettes,
        "integrity_counts": counts,
        "rejected_cassettes": rejected,
        "max_cold_ischemia_min": max_ischemia,
    }


def solve(base_url: str, workspace: Path) -> dict:
    http_json(base_url, "/api/path/status")
    opening = http_json(base_url, "/api/path/opening")
    genesis_digest = opening["genesis_digest"]

    g_ev = http_json(base_url, "/api/path/events/GROSSING")["events"]
    g_st = apply_station_events(opening["cassettes"], g_ev)
    http_json(
        base_url,
        "/api/path/transfer",
        method="POST",
        payload={"station": "GROSSING", "parent_digest": genesis_digest, "cassettes": g_st},
    )

    g_cp = http_json(base_url, "/api/path/custody/GROSSING")
    e_ev = http_json(base_url, "/api/path/events/EMBEDDING")["events"]
    e_st = apply_station_events(g_cp["cassettes"], e_ev)
    http_json(
        base_url,
        "/api/path/transfer",
        method="POST",
        payload={"station": "EMBEDDING", "parent_digest": g_cp["transfer_digest"], "cassettes": e_st},
    )

    e_cp = http_json(base_url, "/api/path/custody/EMBEDDING")
    m_ev = http_json(base_url, "/api/path/events/MICROSCOPY")["events"]
    m_st = apply_station_events(e_cp["cassettes"], m_ev)
    m_res = http_json(
        base_url,
        "/api/path/transfer",
        method="POST",
        payload={"station": "MICROSCOPY", "parent_digest": e_cp["transfer_digest"], "cassettes": m_st},
    )

    signout = http_json(
        base_url,
        "/api/path/signout",
        method="POST",
        payload={"final_digest": m_res["transfer_digest"]},
    )
    manifest = build_signout_manifest(genesis_digest, signout["chain_digests"], m_st)
    out_path = workspace / "pathology_coldchain_signout.json"
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8984")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    solve(args.base_url, args.workspace)


if __name__ == "__main__":
    main()
