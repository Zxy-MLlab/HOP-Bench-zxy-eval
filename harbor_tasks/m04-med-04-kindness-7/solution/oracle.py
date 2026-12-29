#!/usr/bin/env python3
"""Reference oracle for m04-med-04-kindness-7."""
from __future__ import annotations
import json, urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9039"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    wards = {w["ward_id"]: dict(w) for w in api("GET", "/api/abx/wards")["wards"]}
    weights = api("GET", "/api/abx/ddd-factors")["weight_by_class"]
    rules = api("GET", "/api/abx/stewardship-rules")
    closed: set[str] = set()

    for b in ("B1", "B2", "B3", "B4"):
        for rec in api("GET", f"/api/abx/stream/{b}")["records"]:
            if rec.get("event_class") != "STEWARDSHIP_OVERRIDE_NOTICE":
                continue
            wid, act = rec["ward_id"], rec["action"]
            if act == "DOT_RECONCILIATION":
                wards[wid]["dot_days"] += int(rec["delta_dot_days"])
            elif act == "FORMULARY_SWITCH":
                wards[wid]["drug_class"] = rec["new_drug_class"]
            elif act == "WARD_CLOSURE":
                closed.add(wid)

    active = sorted(wid for wid in wards if wid not in closed)
    burden = {}
    for wid in active:
        w = wards[wid]
        score = w["dot_days"] * weights[w["drug_class"]]
        if w["dot_days"] >= rules["high_burden_dot_threshold"]:
            score += rules["escalated_audit_penalty_pts"]
        burden[wid] = score

    total = sum(burden.values())
    sub = api("POST", "/api/abx/submit", {"active_wards": active, "total_burden_score": total})

    report = {
        "task_id": "m04-med-04-kindness-7",
        "active_wards": active,
        "closed_wards": sorted(closed),
        "burden_by_ward": burden,
        "total_burden_score": total,
        "seal": sub["seal"],
    }
    Path("/workspace/icu_antimicrobial_surveillance.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
