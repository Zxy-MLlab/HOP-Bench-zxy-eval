#!/usr/bin/env python3
"""6-case local self-check for m04-med-10-dhtaaa123."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19042
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/service/dial_stream_cli.py")


def cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ, DIAL_STREAM_URL=BASE, PYTHONDONTWRITEBYTECODE="1")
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
    raise RuntimeError("dial_daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/dial_daemon.py"),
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
        cli("quarter", "Q2")
    session_id = cli("session-open")[1]["session_id"]
    centers = {c["center_id"]: dict(c) for c in cli("centers")[1]["centers"]}
    action_level = int(cli("standards")[1]["action_level_milli_eu"])
    quarantined: set[str] = set()
    total_bytes = 0

    for q in ("Q1", "Q2", "Q3", "Q4"):
        if drop_q4 and q == "Q4":
            continue
        _, payload = cli("quarter", q)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("record_type") != "BINDING_WATER_DIRECTIVE":
                continue
            cid, d = rec["center_id"], rec["directive"]
            if d in ("RO_MEMBRANE_DRIFT", "DISINFECTION_RESET"):
                centers[cid]["endotoxin_milli_eu"] += int(rec["delta_milli_eu"])
            elif d == "STATION_EXPANSION":
                centers[cid]["stations"] += int(rec["delta_stations"])
            elif d == "WATER_LOOP_QUARANTINE":
                quarantined.add(cid)

    if not drop_q4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("quarter", "Q9", allow_fail=True)
        cli("quarter", "Q0", allow_fail=True)

    active = sorted(cid for cid in centers if cid not in quarantined)
    exceedances = sorted(cid for cid in active if centers[cid]["endotoxin_milli_eu"] >= action_level)
    load_by_center = {cid: centers[cid]["stations"] * centers[cid]["endotoxin_milli_eu"] for cid in active}
    total_load = sum(load_by_center.values())

    _, chk = cli(
        "check-compliance",
        "--session-id", session_id,
        "--active", ",".join(active),
        "--exceedances", ",".join(exceedances),
        "--total-load", str(total_load),
    )
    _, sealed = cli("seal-audit", "--ticket", chk["ticket"], "--total-load", str(total_load))

    if not skip_file:
        (ws / "dialysis_water_audit.json").write_text(
            json.dumps({
                "task_id": "m04-med-10-dhtaaa123",
                "session_id": session_id,
                "active_centers": active,
                "quarantined_centers": sorted(quarantined),
                "exceedance_centers": exceedances,
                "compliance_load_by_center": load_by_center,
                "total_compliance_load": total_load,
                "ticket": chk["ticket"],
                "seal": sealed["seal"],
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
