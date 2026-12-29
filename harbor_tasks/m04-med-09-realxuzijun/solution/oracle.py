#!/usr/bin/env python3
"""Reference oracle for m04-med-09-realxuzijun."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9041"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    arms = {a["arm_id"]: dict(a) for a in api("GET", "/api/imm/arms")["arms"]}
    weights = api("GET", "/api/imm/assay-calibration")["adjuvant_potency_weight"]
    crit = api("GET", "/api/imm/dsmb-criteria")
    halted: set[str] = set()

    for iv in ("T1", "T2", "T3", "T4"):
        for rec in api("GET", f"/api/imm/stream/{iv}")["records"]:
            if rec.get("event_class") != "DSMB_PROTOCOL_AMENDMENT":
                continue
            aid, amd = rec["arm_id"], rec["amendment"]
            if amd == "ASSAY_RETEST":
                arms[aid]["mean_gmt"] += int(rec["delta_gmt"])
            elif amd == "PROTOCOL_DEVIATION_EXCLUSION":
                arms[aid]["evaluable_n"] += int(rec["delta_n"])
            elif amd == "ARM_HALTED_FUTILITY":
                halted.add(aid)

    evaluable = sorted(aid for aid in arms if aid not in halted)
    scores = {}
    for aid in evaluable:
        a = arms[aid]
        sc = (a["evaluable_n"] * a["mean_gmt"] * weights[a["adjuvant"]]) // 10
        if a["mean_gmt"] >= crit["seroconversion_gmt_floor"]:
            sc += crit["booster_bonus_pts"]
        scores[aid] = sc

    total = sum(scores.values())
    lock = api("POST", "/api/imm/lock-check", {"evaluable_arms": evaluable})
    sign = api("POST", "/api/imm/signoff", {
        "evaluable_arms": evaluable,
        "total_immunogenicity_score": total,
        "lock_token": lock["lock_token"],
    })

    report = {
        "task_id": "m04-med-09-realxuzijun",
        "evaluable_arms": evaluable,
        "halted_arms": sorted(halted),
        "score_by_arm": scores,
        "total_immunogenicity_score": total,
        "lock_token": lock["lock_token"],
        "seal": sign["seal"],
    }
    Path("/workspace/vaccine_immunogenicity_ledger.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
