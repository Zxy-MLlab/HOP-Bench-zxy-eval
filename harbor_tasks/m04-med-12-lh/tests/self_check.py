#!/usr/bin/env python3
"""6-case local self-check for m04-med-12-lh."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19044
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/service/bld_stream_cli.py")


def cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ, BLD_STREAM_URL=BASE, PYTHONDONTWRITEBYTECODE="1")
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
    raise RuntimeError("bld_daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/bld_daemon.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_p4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        cli("period", "P2")
    recon_id = cli("recon-start")[1]["recon_id"]
    sats = {s["satellite_id"]: dict(s) for s in cli("satellites")[1]["satellites"]}
    tariffs = cli("tariffs")[1]["unit_tariffs_usd"]
    offline: set[str] = set()
    total_bytes = 0

    for p in ("P1", "P2", "P3", "P4"):
        if drop_p4 and p == "P4":
            continue
        _, payload = cli("period", p)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("tag") != "AABB_BINDING_VARIANCE":
                continue
            sid, code = rec["satellite_id"], rec["code"]
            if code in ("COLD_CHAIN_EXCURSION", "SALVAGE_RECLASSIFY"):
                sats[sid]["wasted_units"] += int(rec["delta_wasted"])
            elif code == "EMERGENCY_TRANSFER_IN":
                sats[sid]["issued_units"] += int(rec["delta_issued"])
            elif code == "SATELLITE_OFFLINE":
                offline.add(sid)

    if not drop_p4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("period", "P9", allow_fail=True)
        cli("period", "P0", allow_fail=True)

    active = sorted(sid for sid in sats if sid not in offline)
    cost_by_sat = {sid: sats[sid]["wasted_units"] * int(tariffs[sats[sid]["component"]]) for sid in active}
    total_issued = sum(sats[sid]["issued_units"] for sid in active)
    total_cost = sum(cost_by_sat.values())

    _, val = cli(
        "validate-wastage",
        "--recon-id", recon_id,
        "--active", ",".join(active),
        "--total-issued", str(total_issued),
    )
    _, att = cli(
        "attest",
        "--val-token", val["val_token"],
        "--total-wastage-cost-usd", str(total_cost),
    )

    if not skip_file:
        (ws / "blood_utilization_audit.json").write_text(
            json.dumps({
                "task_id": "m04-med-12-lh",
                "recon_id": recon_id,
                "active_satellites": active,
                "offline_satellites": sorted(offline),
                "wastage_cost_by_satellite_usd": cost_by_sat,
                "total_issued_units": total_issued,
                "total_wastage_cost_usd": total_cost,
                "val_token": val["val_token"],
                "seal": att["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_p4=True))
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
