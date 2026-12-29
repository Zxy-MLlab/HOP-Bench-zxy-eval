#!/usr/bin/env python3
"""Reference oracle for m04-sec-03-kindness-7."""
from __future__ import annotations
import json
import os
import urllib.request
from pathlib import Path

BASE = os.environ.get("SIEM_STREAM_URL", "http://127.0.0.1:9049")


def api(method: str, path: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def main() -> None:
    pol = api("GET", "/api/siem/policy")
    cap, pen = int(pol["suppression_cap"]), int(pol["excess_penalty"])
    tenants = {t["tenant_id"]: dict(t) for t in api("GET", "/api/siem/tenants")["tenants"]}
    offboarded: set[str] = set()

    def apply_quarter(qid: str) -> list[str]:
        found: list[str] = []
        for ev in api("GET", f"/api/siem/quarter/{qid}")["events"]:
            if ev.get("tag") != "BINDING_SUPPRESSION_DIRECTIVE":
                continue
            found.append(ev["directive_id"])
            tid, act = ev["tenant_id"], ev["action"]
            if act in ("ADD_SUPPRESSION", "REVOKE_SUPPRESSION"):
                tenants[tid]["suppressed_rules"] += int(ev["delta_rules"])
            elif act == "ESCALATE_WEIGHT":
                tenants[tid]["rule_weight"] += int(ev["delta_weight"])
            elif act == "TENANT_OFFBOARDED":
                offboarded.add(tid)
        return found

    h1_ids = apply_quarter("Q1") + apply_quarter("Q2")
    api("POST", "/api/siem/checkpoint/H1", {"quarters": ["Q1", "Q2"], "directive_ids": h1_ids})

    h2_ids = apply_quarter("Q3") + apply_quarter("Q4")
    api("POST", "/api/siem/checkpoint/H2", {"quarters": ["Q3", "Q4"], "directive_ids": h2_ids})

    active = sorted(tid for tid in tenants if tid not in offboarded)
    exposure = {
        tid: tenants[tid]["suppressed_rules"] * tenants[tid]["rule_weight"]
        + max(0, tenants[tid]["suppressed_rules"] - cap) * pen
        for tid in active
    }
    total = sum(exposure.values())
    api("POST", "/api/siem/reconcile", {"active_tenants": active, "offboarded_tenants": sorted(offboarded), "total_exposure": total})
    sealed = api("POST", "/api/siem/seal", {"total_exposure": total})

    report = {
        "task_id": "m04-sec-03-kindness-7",
        "active_tenants": active,
        "offboarded_tenants": sorted(offboarded),
        "exposure_by_tenant": exposure,
        "total_exposure": total,
        "seal_token": sealed["seal_token"],
    }
    Path("/workspace/siem_suppression_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
