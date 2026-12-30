#!/usr/bin/env python3
"""6-case local self-check for m04-fin-16-kindness-7."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19038
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/service/whr_stream_cli.py")


def cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ, WHR_STREAM_URL=BASE, PYTHONDONTWRITEBYTECODE="1")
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
    raise RuntimeError("whr_daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/whr_daemon.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_m4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        cli("stream", "M2")
    lots = {x["lot_id"]: dict(x) for x in cli("lots")[1]["lots"]}
    tariffs = cli("tariffs")[1]["daily_cents_per_ton"]
    rules = cli("grade-rules")[1]
    cancelled: set[str] = set()
    total_bytes = 0

    for m in ("M1", "M2", "M3", "M4"):
        if drop_m4 and m == "M4":
            continue
        _, payload = cli("stream", m)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("record_type") != "WAREHOUSE_CUSTODY_DIRECTIVE":
                continue
            lid, d = rec["lot_id"], rec["directive"]
            if d == "PARTIAL_LOADOUT":
                lots[lid]["metric_tons"] += int(rec["delta_tons"])
            elif d == "GRADE_DOWNGRADE":
                lots[lid]["grade_tier"] = rec["new_grade"]
            elif d == "WARRANT_CANCELLED":
                cancelled.add(lid)
            elif d == "STORAGE_EXTEND":
                lots[lid]["storage_days"] += int(rec["delta_days"])

    if not drop_m4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("stream", "M9", allow_fail=True)
        cli("stream", "M0", allow_fail=True)

    active = sorted(lid for lid in lots if lid not in cancelled)
    accruals = {}
    for lid in active:
        x = lots[lid]
        usd = (x["metric_tons"] * x["storage_days"] * tariffs[x["metal"]]) // 100
        if x["metric_tons"] >= rules["bulk_discount_tons"]:
            usd -= rules["bulk_discount_usd"]
        if x["grade_tier"] == "OFF_GRADE":
            usd += rules["off_grade_surcharge_usd"]
        accruals[lid] = usd

    total = sum(accruals.values())
    _, fin = cli("finalize", "--active-lots", ",".join(active), "--total-accrual-usd", str(total))

    if not skip_file:
        (ws / "whr_storage_accrual.json").write_text(
            json.dumps({
                "task_id": "m04-fin-16-kindness-7",
                "active_lots": active,
                "cancelled_lots": sorted(cancelled),
                "accrual_usd_by_lot": accruals,
                "total_accrual_usd": total,
                "seal": fin["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_m4=True))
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
