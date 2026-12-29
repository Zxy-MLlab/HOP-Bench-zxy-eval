#!/usr/bin/env python3
"""6-case local self-check for m04-med-04-kindness-7."""
from __future__ import annotations
import json, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19039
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
    raise RuntimeError("abx_stream_svc did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/abx_stream_svc.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_b4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/abx/stream/B2")
    wards = {w["ward_id"]: dict(w) for w in req("GET", "/api/abx/wards")[1]["wards"]}
    weights = req("GET", "/api/abx/ddd-factors")[1]["weight_by_class"]
    rules = req("GET", "/api/abx/stewardship-rules")[1]
    closed: set[str] = set()
    total_bytes = 0

    for b in ("B1", "B2", "B3", "B4"):
        if drop_b4 and b == "B4":
            continue
        st, payload = req("GET", f"/api/abx/stream/{b}")
        assert st == 200
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("event_class") != "STEWARDSHIP_OVERRIDE_NOTICE":
                continue
            wid, act = rec["ward_id"], rec["action"]
            if act == "DOT_RECONCILIATION":
                wards[wid]["dot_days"] += int(rec["delta_dot_days"])
            elif act == "FORMULARY_SWITCH":
                wards[wid]["drug_class"] = rec["new_drug_class"]
            elif act == "WARD_CLOSURE":
                closed.add(wid)

    if not drop_b4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        req("GET", "/api/abx/stream/B9")
        req("GET", "/api/abx/unknown")

    active = sorted(wid for wid in wards if wid not in closed)
    burden = {}
    for wid in active:
        w = wards[wid]
        score = w["dot_days"] * weights[w["drug_class"]]
        if w["dot_days"] >= rules["high_burden_dot_threshold"]:
            score += rules["escalated_audit_penalty_pts"]
        burden[wid] = score

    total = sum(burden.values())
    sub = req("POST", "/api/abx/submit", {"active_wards": active, "total_burden_score": total})[1]

    if not skip_file:
        (ws / "icu_antimicrobial_surveillance.json").write_text(
            json.dumps({
                "task_id": "m04-med-04-kindness-7",
                "active_wards": active,
                "closed_wards": sorted(closed),
                "burden_by_ward": burden,
                "total_burden_score": total,
                "seal": sub["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_b4=True))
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
