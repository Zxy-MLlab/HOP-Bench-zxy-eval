#!/usr/bin/env python3
"""6-case local self-check for m04-fin-15-fyzev."""
from __future__ import annotations
import json, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19037
BASE = f"http://127.0.0.1:{PORT}"


def req(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def wait_up() -> None:
    for _ in range(50):
        try:
            if req("GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("fee_stream_svc did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/fee_stream_svc.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_q4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/syndicate/stream/Q2")
    tranches = {t["tranche_id"]: dict(t) for t in req("GET", "/api/syndicate/tranches")[1]["tranches"]}
    sched = req("GET", "/api/syndicate/fee-schedule")[1]
    cb = req("GET", "/api/syndicate/clawback-rules")[1]
    withdrawn: set[str] = set()
    clawbacks: set[str] = set()
    total_bytes = 0

    for q in ("Q1", "Q2", "Q3", "Q4"):
        if drop_q4 and q == "Q4":
            continue
        st, payload = req("GET", f"/api/syndicate/stream/{q}")
        assert st == 200
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("event_class") != "SYNDICATE_FEE_DIRECTIVE":
                continue
            tid, act = rec["tranche_id"], rec["action"]
            if act == "FEE_STEP_UP":
                tranches[tid]["arrangement_bps"] += int(rec["delta_bps"])
            elif act == "COMMITMENT_UPSIZE":
                tranches[tid]["commitment_m"] += int(rec["delta_commitment_m"])
            elif act == "TRANCHE_WITHDRAWN":
                withdrawn.add(tid)
            elif act == "CLAWBACK_ASSESSMENT":
                clawbacks.add(tid)

    if not drop_q4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        req("GET", "/api/syndicate/stream/Q9")
        req("GET", "/api/syndicate/unknown")

    active = sorted(tid for tid in tranches if tid not in withdrawn)
    fees = {}
    for tid in active:
        t = tranches[tid]
        gross = t["commitment_m"] * t["arrangement_bps"] * sched["bps_multiplier_usd"]
        if t["commitment_m"] >= sched["rebate_threshold_m"]:
            gross -= sched["underwriting_rebate_usd"]
        lead = (gross * t["lead_share_pct"]) // 100
        if tid in clawbacks:
            lead = (lead * (100 - cb["clawback_rate_pct"])) // 100
        fees[tid] = lead

    total = sum(fees.values())
    res = req("POST", "/api/syndicate/settle", {"active_tranches": active, "total_lead_fee_usd": total})[1]

    if not skip_file:
        (ws / "syndicate_fee_audit.json").write_text(
            json.dumps({
                "task_id": "m04-fin-15-fyzev",
                "active_tranches": active,
                "withdrawn_tranches": sorted(withdrawn),
                "clawback_tranches": sorted(clawbacks),
                "lead_fee_by_tranche_usd": fees,
                "total_lead_fee_usd": total,
                "seal": res["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_q4=True))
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
