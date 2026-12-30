#!/usr/bin/env python3
"""Reference oracle for m07-sec-11-fyzev."""
from __future__ import annotations

import argparse
import json
import urllib.request
from pathlib import Path


def call(base: str, method: str, path: str, body=None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        base + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8997")
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()
    base = args.base_url.rstrip("/")

    incident = call(base, "GET", "/waf/v2/incident")
    candidates = call(base, "GET", "/waf/v2/rules/candidates")["rules"]
    routes = call(base, "GET", "/waf/v2/traffic/baseline")["routes"]

    max_fp = float(incident["max_fp_rate_pct"])
    max_cost = float(incident["max_regex_cost_ms"])
    protected = set(incident["protected_healthchecks"])

    approved = []
    rejected = {}
    for r in sorted(candidates, key=lambda x: x["rule_id"]):
        rid = r["rule_id"]
        tpath = r["target_path"]
        route_budget = float(routes.get(tpath, {}).get("fp_budget_pct", max_fp))
        if not r["syntax_valid"]:
            rejected[rid] = "INVALID_REGEX_SYNTAX"
        elif r["targets_healthcheck"] or tpath in protected:
            rejected[rid] = "BLOCKS_HEALTHCHECK_PATH"
        elif float(r["regex_cost_ms"]) > max_cost:
            rejected[rid] = "LATENCY_BUDGET_EXCEEDED"
        elif float(r["dryrun_fp_rate_pct"]) > min(max_fp, route_budget):
            rejected[rid] = "DRYRUN_FP_EXCEEDED"
        else:
            approved.append({"rule_id": rid, "target_path": tpath, "action": r["action"]})

    call(
        base,
        "POST",
        "/waf/v2/rules/dryrun",
        {"approved_rules": [a["rule_id"] for a in approved], "rejected_rules": rejected},
    )
    pops = call(base, "GET", "/waf/v2/edge/pops")["active_pops"]
    call(
        base,
        "POST",
        "/waf/v2/rules/push",
        {"target_pops": pops, "rules": approved, "rejected_rules": rejected},
    )
    call(base, "GET", "/waf/v2/edge/propagation")
    rb1 = call(base, "GET", "/waf/v2/telemetry/readback")

    adjusted = []
    for entry in rb1["rules"]:
        if entry["status"] != "HEALTHY":
            call(
                base,
                "POST",
                "/waf/v2/rules/adjust",
                {
                    "rule_id": entry["rule_id"],
                    "new_action": "COUNT_AND_ALERT",
                    "reason": "LIVE_FP_SPIKE_MITIGATION",
                },
            )
            adjusted.append(entry["rule_id"])

    call(base, "GET", "/waf/v2/edge/remediation-status")
    rb2 = call(base, "GET", "/waf/v2/telemetry/readback")
    assert rb2["all_within_budget"] is True and rb2["noisy_rule_count"] == 0

    seal = call(base, "POST", "/waf/v2/incident/seal", {})
    deliverable = {
        "task_id": "m07-sec-11-fyzev",
        "incident_id": seal["incident_id"],
        "deployed_rules": sorted(a["rule_id"] for a in approved),
        "rejected_rules": {k: rejected[k] for k in sorted(rejected)},
        "adjusted_rules": sorted(adjusted),
        "final_rule_actions": {k: seal["final_rule_actions"][k] for k in sorted(seal["final_rule_actions"])},
        "max_live_fp_rate_pct": seal["max_live_fp_rate_pct"],
        "telemetry_verified": seal["telemetry_verified"],
        "closure_seal": seal["closure_seal"],
    }
    args.workspace.mkdir(parents=True, exist_ok=True)
    (args.workspace / "waf_incident_closure.json").write_text(
        json.dumps(deliverable, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
