#!/usr/bin/env python3
"""6-case local self-check for m04-med-14-wrqgh."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19046
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/bin/rpm-stream")


def guard_bin_perms() -> None:
    bin_dir = ROOT / "environment" / "bin"
    if bin_dir.is_dir():
        for p in bin_dir.iterdir():
            if p.is_file():
                try:
                    os.chmod(p, 0o755)
                except OSError:
                    pass


def cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ, RPM_STREAM_URL=BASE, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run([sys.executable, "-B", CLI, *args], capture_output=True, text=True, env=env)
    if proc.returncode != 0 and not allow_fail:
        raise RuntimeError(f"CLI failed: {proc.stdout} {proc.stderr}")
    return proc.returncode, json.loads(proc.stdout)


def wait_up() -> None:
    for _ in range(50):
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("rpm_daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/rpm_daemon.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_s4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        cli("cycle", "S2")
    audit_id = cli("init-audit")[1]["audit_id"]
    cohorts = {c["cohort_id"]: dict(c) for c in cli("cohorts")[1]["cohorts"]}
    rates = cli("triage-rates")[1]["triage_rates_usd"]
    sla = cli("sla-policy")[1]
    bonus = int(sla["sla_bonus_per_cohort_usd"])
    max_alerts = int(sla["max_red_alerts_for_bonus"])
    paused: set[str] = set()
    total_bytes = 0

    for cyc in ("S1", "S2", "S3", "S4"):
        if drop_s4 and cyc == "S4":
            continue
        _, payload = cli("cycle", cyc)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("event_class") != "RPM_BINDING_ESCALATION":
                continue
            cid, code = rec["cohort_id"], rec["code"]
            if code in ("SPO2_CLUSTER_SPIKE", "CUFF_ARTIFACT_DISMISS"):
                cohorts[cid]["red_alerts"] += int(rec["delta_alerts"])
            elif code == "ENROLLMENT_SYNC_ADD":
                cohorts[cid]["enrolled_patients"] += int(rec["delta_patients"])
            elif code == "GATEWAY_OUTAGE_PAUSE":
                paused.add(cid)

    if not drop_s4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("cycle", "S9", allow_fail=True)
        cli("cycle", "S0", allow_fail=True)

    active = sorted(cid for cid in cohorts if cid not in paused)
    net_by_cohort: dict[str, int] = {}
    for cid in active:
        alerts = cohorts[cid]["red_alerts"]
        gross = alerts * int(rates[cohorts[cid]["pathway"]])
        credit = bonus if alerts <= max_alerts else 0
        net_by_cohort[cid] = gross - credit

    total_patients = sum(cohorts[cid]["enrolled_patients"] for cid in active)
    total_net_usd = sum(net_by_cohort.values())

    _, staged = cli(
        "stage-escalations",
        "--audit-id", audit_id,
        "--active", ",".join(active),
        "--total-patients", str(total_patients),
    )
    _, finalized = cli(
        "finalize-audit",
        "--stage-ref", staged["stage_ref"],
        "--total-net-escalation-usd", str(total_net_usd),
    )

    if not skip_file:
        (ws / "rpm_escalation_audit.json").write_text(
            json.dumps({
                "task_id": "m04-med-14-wrqgh",
                "audit_id": audit_id,
                "active_cohorts": active,
                "paused_cohorts": sorted(paused),
                "net_escalation_by_cohort_usd": net_by_cohort,
                "total_enrolled_patients": total_patients,
                "total_net_escalation_usd": total_net_usd,
                "stage_ref": staged["stage_ref"],
                "attestation_code": finalized["attestation_code"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    guard_bin_perms()
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_s4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({
        "oracle": r_ok["overall"], "nop": r_nop["overall"],
        "drop_batch": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "skip_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
