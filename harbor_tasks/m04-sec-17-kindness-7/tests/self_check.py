#!/usr/bin/env python3
"""6-case local self-check for m04-sec-17-kindness-7."""
from __future__ import annotations


def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / "environment"
    for _sub in ("bin", "cli"):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try:
                        os.chmod(_f, 0o755)
                    except OSError:
                        pass


_hop_chmod_bins()

import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19057
BASE = f"http://127.0.0.1:{PORT}"


def api(method: str, path: str, body: dict | None = None, ok: bool = True):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if ok:
            raise
        return e.code


def wait_up() -> None:
    for _ in range(40):
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=1) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen([
            sys.executable, "-B", str(ROOT / "environment/service/edr_daemon.py"),
            "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld),
        ])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_w4=False, wrong_order=False, add_noise=False, skip_file=False):
    fleets = {f["fleet_id"]: dict(f) for f in api("GET", "/api/edr/fleets")["fleets"]}
    weights = api("GET", "/api/edr/weights")
    spen = int(weights["stale_sensor_penalty"])
    quarantined: set[str] = set()
    seq = ("W2", "W1", "W3", "W4") if wrong_order else ("W1", "W2", "W3", "W4")
    total_bytes = 0

    for wid in seq:
        if drop_w4 and wid == "W4":
            continue
        payload = api("GET", f"/api/edr/window/{wid}")
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        did = ""
        for hb in payload["heartbeats"]:
            if hb.get("tag") != "POSTURE_DRIFT_DIRECTIVE":
                continue
            did = hb["directive_id"]
            fid, act = hb["fleet_id"], hb["action"]
            if act == "REMEDIATE_HOSTS":
                fleets[fid]["drifted_hosts"] += int(hb["delta_hosts"])
            elif act == "SENSOR_HEARTBEAT_LOSS":
                fleets[fid]["stale_sensors"] += int(hb["delta_stale"])
            elif act == "ESCALATE_TIER":
                fleets[fid]["risk_tier"] += int(hb["delta_tier"])
            elif act == "QUARANTINE_FLEET":
                quarantined.add(fid)
        api("POST", f"/api/edr/record/{wid}", {"directive_id": did})

    if not drop_w4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        api("GET", "/api/edr/window/W9", ok=False)
        api("GET", "/api/edr/window/W9", ok=False)

    active = sorted(fid for fid in fleets if fid not in quarantined)
    drift = {
        fid: fleets[fid]["drifted_hosts"] * fleets[fid]["risk_tier"] + fleets[fid]["stale_sensors"] * spen
        for fid in active
    }
    total = sum(drift.values())
    api("POST", "/api/edr/reconcile", {
        "active_fleets": active,
        "quarantined_fleets": sorted(quarantined),
        "total_drift_index": total,
    })
    sig = api("POST", "/api/edr/sign", {"total_drift_index": total})
    if not skip_file:
        (ws / "edr_posture_reconciliation.json").write_text(json.dumps({
            "task_id": "m04-sec-17-kindness-7",
            "active_fleets": active,
            "quarantined_fleets": sorted(quarantined),
            "drift_index_by_fleet": drift,
            "total_drift_index": total,
            "posture_seal": sig["posture_seal"],
        }, indent=2) + "\n", encoding="utf-8")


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
        "drop_w4": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "no_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
