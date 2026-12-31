#!/usr/bin/env python3
"""6-case local self-check for m06-med-10-dhtaaa123."""
from __future__ import annotations
import json, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 18968
BASE = f"http://127.0.0.1:{PORT}"


def req(m, p, b=None):
    data = json.dumps(b).encode() if b is not None else None
    r = urllib.request.Request(BASE + p, data=data, method=m, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def wait_up():
    for _ in range(40):
        try:
            if req("GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("service did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen([sys.executable, str(ROOT / "environment/service/bloodbank_svc.py"), "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate(); proc.wait(timeout=5)


def oracle_run(ws: Path, blind_retry_504=False, skip_503_retry=False, wrong_order=False, add_noise=False):
    if wrong_order:
        req("GET", "/api/blood/inventory")
    orders = req("GET", "/api/blood/orders")[1]["orders"]
    if not wrong_order:
        req("GET", "/api/blood/inventory")
    excluded = sorted(o["order_id"] for o in orders if o["crossmatch"] != "COMPATIBLE")
    receipts = {}
    for o in orders:
        if o["crossmatch"] != "COMPATIBLE":
            continue
        oid = o["order_id"]
        st, resp = req("POST", "/api/blood/dispatch", {"order_id": oid})
        if st == 200:
            receipts[oid] = resp["receipt"]
        elif st == 503:
            if not skip_503_retry:
                st2, resp2 = req("POST", "/api/blood/dispatch", {"order_id": oid})
                assert st2 == 200
                receipts[oid] = resp2["receipt"]
        elif st == 504:
            if blind_retry_504:
                st2, _ = req("POST", "/api/blood/dispatch", {"order_id": oid})
                assert st2 == 409
            dispatched = {d["order_id"]: d["receipt"] for d in req("GET", "/api/blood/dispatches")[1]["dispatches"]}
            receipts[oid] = dispatched[oid]
        elif st == 409 and resp.get("error") == "stale_version_conflict":
            etag = req("GET", "/api/blood/dispatches")[1]["etag"]
            st2, resp2 = req("POST", "/api/blood/dispatch", {"order_id": oid, "etag": etag})
            assert st2 == 200
            receipts[oid] = resp2["receipt"]
    if add_noise:
        req("GET", "/api/blood/unknown")
        req("GET", "/api/blood/unknown")
    seal = req("POST", "/api/blood/seal", {})[1]
    (ws / "bloodbank_dispatch_manifest.json").write_text(json.dumps({
        "task_id": "m06-med-10-dhtaaa123",
        "dispatched_orders": sorted(receipts.keys()),
        "excluded_orders": excluded,
        "receipts": {k: receipts[k] for k in sorted(receipts)},
        "total_units": seal["total_units"],
        "seal": seal["seal"],
    }), encoding="utf-8")


def main():
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_dup = run_case(lambda ws: oracle_run(ws, blind_retry_504=True))
    assert r_dup["task_accuracy"] == 0.0 and r_dup["dup_or_incompat"], r_dup
    r_503 = run_case(lambda ws: oracle_run(ws, skip_503_retry=True))
    assert r_503["task_accuracy"] == 0.0 and r_503["completeness"] < 1.0, r_503
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    print("SELF_CHECK PASSED:", json.dumps({"oracle": r_ok["overall"], "nop": r_nop["overall"], "blind_504": r_dup["overall"], "skip_503": r_503["overall"], "wrong_order": r_ord["order"], "noise_focus": r_noi["focus"]}))


if __name__ == "__main__":
    main()
