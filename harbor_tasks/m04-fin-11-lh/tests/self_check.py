#!/usr/bin/env python3
"""6-case local self-check for m04-fin-11-lh."""
from __future__ import annotations
import json, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19034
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
    raise RuntimeError("sl_stream_svc did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/sl_stream_svc.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_c4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/sl/cycles/C1")
    pools = {p["pool_id"]: dict(p) for p in req("GET", "/api/sl/pools")[1]["pools"]}
    suspended: set[str] = set()
    total_bytes = 0

    for c in ("C1", "C2", "C3", "C4"):
        if drop_c4 and c == "C4":
            continue
        st, payload = req("GET", f"/api/sl/cycles/{c}")
        assert st == 200
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("marker") != "PB_BINDING_RERATE":
                continue
            pid, kind = rec["pool_id"], rec["kind"]
            if kind in ("SPECIAL_RERATE", "REBATE_BUMP"):
                pools[pid]["rebate_bps"] += int(rec["delta_bps"])
            elif kind == "COLLATERAL_RECALL":
                pools[pid]["collateral_m"] += int(rec["delta_collateral_m"])
            elif kind == "POOL_SUSPEND":
                suspended.add(pid)

    if not drop_c4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        req("GET", "/api/sl/cycles/C9")
        req("GET", "/api/sl/invalid")

    active = sorted(pid for pid in pools if pid not in suspended)
    rebates = {pid: pools[pid]["collateral_m"] * pools[pid]["rebate_bps"] * 25 for pid in active}
    total = sum(rebates.values())
    staged = req("POST", "/api/sl/stage", {"active_pools": active, "rebate_by_pool": rebates})[1]
    fin = req("POST", "/api/sl/finalize", {"stage_token": staged["stage_token"], "total_rebate_usd": total})[1]

    if not skip_file:
        (ws / "stock_loan_rebates.json").write_text(
            json.dumps({
                "task_id": "m04-fin-11-lh",
                "active_pools": active,
                "suspended_pools": sorted(suspended),
                "rebate_by_pool_usd": rebates,
                "total_rebate_usd": total,
                "stage_token": staged["stage_token"],
                "seal": fin["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_c4=True))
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
