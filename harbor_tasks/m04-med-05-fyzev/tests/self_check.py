#!/usr/bin/env python3
"""6-case local self-check for m04-med-05-fyzev."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19040
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/service/bio_stream_cli.py")


def cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ, BIO_STREAM_URL=BASE, PYTHONDONTWRITEBYTECODE="1")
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
    raise RuntimeError("bio_daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/bio_daemon.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_w4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        cli("window", "W2")
    freezers = {f["freezer_id"]: dict(f) for f in cli("freezers")[1]["freezers"]}
    risk = cli("stability")[1]["risk_unit_per_min"]
    pol = cli("policy")[1]
    condemned: set[str] = set()
    total_bytes = 0

    for w in ("W1", "W2", "W3", "W4"):
        if drop_w4 and w == "W4":
            continue
        _, payload = cli("window", w)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("record_type") != "COLDCHAIN_DEVIATION_EVENT":
                continue
            fid, code = rec["freezer_id"], rec["event_code"]
            if code in ("LN2_VALVE_DRIFT", "SENSOR_RECALIBRATION"):
                freezers[fid]["excursion_minutes"] += int(rec["delta_excursion_min"])
            elif code == "ALIQUOT_TRANSFER":
                freezers[fid]["stored_aliquots"] += int(rec["delta_aliquots"])
            elif code == "UNIT_CONDEMNED":
                condemned.add(fid)

    if not drop_w4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("window", "W9", allow_fail=True)
        cli("window", "W0", allow_fail=True)

    viable = sorted(fid for fid in freezers if fid not in condemned)
    deg = {}
    for fid in viable:
        f = freezers[fid]
        idx = (f["stored_aliquots"] * f["excursion_minutes"] * risk[f["specimen_type"]]) // 10
        if f["excursion_minutes"] >= pol["critical_excursion_min"]:
            idx += pol["thermal_shock_penalty_units"]
        deg[fid] = idx

    total = sum(deg.values())
    _, cert = cli("certify", "--viable-freezers", ",".join(viable), "--total-degradation-index", str(total))

    if not skip_file:
        (ws / "biobank_coldchain_audit.json").write_text(
            json.dumps({
                "task_id": "m04-med-05-fyzev",
                "viable_freezers": viable,
                "condemned_freezers": sorted(condemned),
                "degradation_by_freezer": deg,
                "total_degradation_index": total,
                "seal": cert["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_w4=True))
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
