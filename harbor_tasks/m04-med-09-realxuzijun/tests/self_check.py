#!/usr/bin/env python3
"""6-case local self-check for m04-med-09-realxuzijun."""
from __future__ import annotations
import json, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19041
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
    raise RuntimeError("imm_stream_svc did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/imm_stream_svc.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_t4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/imm/stream/T2")
    arms = {a["arm_id"]: dict(a) for a in req("GET", "/api/imm/arms")[1]["arms"]}
    weights = req("GET", "/api/imm/assay-calibration")[1]["adjuvant_potency_weight"]
    crit = req("GET", "/api/imm/dsmb-criteria")[1]
    halted: set[str] = set()
    total_bytes = 0

    for iv in ("T1", "T2", "T3", "T4"):
        if drop_t4 and iv == "T4":
            continue
        st, payload = req("GET", f"/api/imm/stream/{iv}")
        assert st == 200
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("event_class") != "DSMB_PROTOCOL_AMENDMENT":
                continue
            aid, amd = rec["arm_id"], rec["amendment"]
            if amd == "ASSAY_RETEST":
                arms[aid]["mean_gmt"] += int(rec["delta_gmt"])
            elif amd == "PROTOCOL_DEVIATION_EXCLUSION":
                arms[aid]["evaluable_n"] += int(rec["delta_n"])
            elif amd == "ARM_HALTED_FUTILITY":
                halted.add(aid)

    if not drop_t4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        req("GET", "/api/imm/stream/T9")
        req("GET", "/api/imm/unknown")

    evaluable = sorted(aid for aid in arms if aid not in halted)
    scores = {}
    for aid in evaluable:
        a = arms[aid]
        sc = (a["evaluable_n"] * a["mean_gmt"] * weights[a["adjuvant"]]) // 10
        if a["mean_gmt"] >= crit["seroconversion_gmt_floor"]:
            sc += crit["booster_bonus_pts"]
        scores[aid] = sc

    total = sum(scores.values())
    lock = req("POST", "/api/imm/lock-check", {"evaluable_arms": evaluable})[1]
    sign = req("POST", "/api/imm/signoff", {
        "evaluable_arms": evaluable,
        "total_immunogenicity_score": total,
        "lock_token": lock["lock_token"],
    })[1]

    if not skip_file:
        (ws / "vaccine_immunogenicity_ledger.json").write_text(
            json.dumps({
                "task_id": "m04-med-09-realxuzijun",
                "evaluable_arms": evaluable,
                "halted_arms": sorted(halted),
                "score_by_arm": scores,
                "total_immunogenicity_score": total,
                "lock_token": lock["lock_token"],
                "seal": sign["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_t4=True))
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
