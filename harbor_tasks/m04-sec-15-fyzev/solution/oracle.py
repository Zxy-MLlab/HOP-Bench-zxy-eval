#!/usr/bin/env python3
"""Reference oracle for m04-sec-15-fyzev."""
from __future__ import annotations
import json
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:9055"


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    gws = {g["gateway_id"]: dict(g) for g in api("GET", "/api/apigw/gateways")["gateways"]}
    thr = api("GET", "/api/apigw/thresholds")
    bpen = int(thr["bypass_penalty"])
    retired: set[str] = set()

    for qid in ("Q1", "Q2", "Q3", "Q4"):
        did = ""
        for rec in api("GET", f"/api/apigw/quarter/{qid}")["records"]:
            if rec.get("tag") != "RATE_ANOMALY_DIRECTIVE":
                continue
            did = rec["directive_id"]
            gid, act = rec["gateway_id"], rec["action"]
            if act == "REDUCE_BURST":
                gws[gid]["burst_incidents"] += int(rec["delta_burst"])
            elif act == "GRANT_BYPASS":
                gws[gid]["bypass_tokens"] += int(rec["delta_bypass"])
            elif act == "RAISE_SEVERITY":
                gws[gid]["severity_weight"] += int(rec["delta_severity"])
            elif act == "RETIRE_GATEWAY":
                retired.add(gid)
        api("POST", f"/api/apigw/checkpoint/{qid}", {"directive_id": did})

    active = sorted(gid for gid in gws if gid not in retired)
    scores = {
        gid: gws[gid]["burst_incidents"] * gws[gid]["severity_weight"] + gws[gid]["bypass_tokens"] * bpen
        for gid in active
    }
    total = sum(scores.values())
    api("POST", "/api/apigw/reconcile", {
        "active_gateways": active,
        "retired_gateways": sorted(retired),
        "total_anomaly_score": total,
    })
    fin = api("POST", "/api/apigw/finalize", {"total_anomaly_score": total})
    out = {
        "task_id": "m04-sec-15-fyzev",
        "active_gateways": active,
        "retired_gateways": sorted(retired),
        "anomaly_score_by_gateway": scores,
        "total_anomaly_score": total,
        "ledger_seal": fin["ledger_seal"],
    }
    Path("/workspace/apigw_rate_ledger.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
