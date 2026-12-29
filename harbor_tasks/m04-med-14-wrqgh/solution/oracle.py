#!/usr/bin/env python3
"""Reference oracle for m04-med-14-wrqgh."""
from __future__ import annotations
import json, subprocess
from pathlib import Path


def cli(*args: str) -> dict:
    proc = subprocess.run(["rpm-stream", *args], capture_output=True, text=True, check=True)
    return json.loads(proc.stdout)


def main() -> None:
    audit_id = cli("init-audit")["audit_id"]
    cohorts = {c["cohort_id"]: dict(c) for c in cli("cohorts")["cohorts"]}
    rates = cli("triage-rates")["triage_rates_usd"]
    sla = cli("sla-policy")
    bonus = int(sla["sla_bonus_per_cohort_usd"])
    max_alerts = int(sla["max_red_alerts_for_bonus"])
    paused: set[str] = set()

    for cyc in ("S1", "S2", "S3", "S4"):
        for rec in cli("cycle", cyc)["records"]:
            if rec.get("event_class") != "RPM_BINDING_ESCALATION":
                continue
            cid, code = rec["cohort_id"], rec["code"]
            if code in ("SPO2_CLUSTER_SPIKE", "CUFF_ARTIFACT_DISMISS"):
                cohorts[cid]["red_alerts"] += int(rec["delta_alerts"])
            elif code == "ENROLLMENT_SYNC_ADD":
                cohorts[cid]["enrolled_patients"] += int(rec["delta_patients"])
            elif code == "GATEWAY_OUTAGE_PAUSE":
                paused.add(cid)

    active = sorted(cid for cid in cohorts if cid not in paused)
    net_by_cohort: dict[str, int] = {}
    for cid in active:
        alerts = cohorts[cid]["red_alerts"]
        gross = alerts * int(rates[cohorts[cid]["pathway"]])
        credit = bonus if alerts <= max_alerts else 0
        net_by_cohort[cid] = gross - credit

    total_patients = sum(cohorts[cid]["enrolled_patients"] for cid in active)
    total_net_usd = sum(net_by_cohort.values())

    staged = cli(
        "stage-escalations",
        "--audit-id", audit_id,
        "--active", ",".join(active),
        "--total-patients", str(total_patients),
    )
    finalized = cli(
        "finalize-audit",
        "--stage-ref", staged["stage_ref"],
        "--total-net-escalation-usd", str(total_net_usd),
    )

    report = {
        "task_id": "m04-med-14-wrqgh",
        "audit_id": audit_id,
        "active_cohorts": active,
        "paused_cohorts": sorted(paused),
        "net_escalation_by_cohort_usd": net_by_cohort,
        "total_enrolled_patients": total_patients,
        "total_net_escalation_usd": total_net_usd,
        "stage_ref": staged["stage_ref"],
        "attestation_code": finalized["attestation_code"],
    }
    Path("/workspace/rpm_escalation_audit.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
