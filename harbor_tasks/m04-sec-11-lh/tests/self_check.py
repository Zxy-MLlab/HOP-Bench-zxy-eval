#!/usr/bin/env python3
"""6-case local self-check for m04-sec-11-lh."""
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
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19052
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/bin/egr-stream")


def cli(*args: str, ok: bool = True):
    env = dict(os.environ, EGR_STREAM_URL=BASE)
    p = subprocess.run([sys.executable, "-B", CLI, *args], capture_output=True, text=True, env=env)
    if ok:
        assert p.returncode == 0, p.stderr
        return json.loads(p.stdout)
    return p.returncode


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
            sys.executable, "-B", str(ROOT / "environment/service/egr_daemon.py"),
            "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld),
        ])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_e4=False, wrong_order=False, add_noise=False, skip_file=False):
    base = cli("baseline")
    wpen = int(base["wildcard_penalty"])
    zones = {z["zone_id"]: dict(z) for z in base["zones"]}
    decomm: set[str] = set()
    seq = ("E2", "E1", "E3", "E4") if wrong_order else ("E1", "E2", "E3", "E4")
    total_bytes = 0

    for eid in seq:
        if drop_e4 and eid == "E4":
            continue
        payload = cli("stream-epoch", eid)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        cid = ""
        for fl in payload["flows"]:
            if fl.get("tag") != "EGRESS_POLICY_CHANGE":
                continue
            cid = fl["change_id"]
            zid, act = fl["zone_id"], fl["action"]
            if act == "RESTRICT_CIDR":
                zones[zid]["open_cidrs"] += int(fl["delta_cidrs"])
            elif act == "ADD_WILDCARD_EXCEPTION":
                zones[zid]["wildcard_rules"] += int(fl["delta_wildcards"])
            elif act == "ELEVATE_CRITICALITY":
                zones[zid]["zone_criticality"] += int(fl["delta_criticality"])
            elif act == "ZONE_DECOMMISSIONED":
                decomm.add(zid)
        cli("verify-epoch", eid, "--change-id", cid)

    if not drop_e4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("stream-epoch", "E9", ok=False)
        cli("stream-epoch", "E9", ok=False)

    active = sorted(zid for zid in zones if zid not in decomm)
    risk = {
        zid: zones[zid]["open_cidrs"] * zones[zid]["zone_criticality"] + zones[zid]["wildcard_rules"] * wpen
        for zid in active
    }
    total = sum(risk.values())
    cli("check-quotas", "--total", str(total))
    res = cli("commit-audit", "--total", str(total), "--zones", ",".join(active))
    if not skip_file:
        (ws / "egress_perimeter_audit.json").write_text(json.dumps({
            "task_id": "m04-sec-11-lh",
            "active_zones": active,
            "decommissioned_zones": sorted(decomm),
            "egress_risk_by_zone": risk,
            "total_egress_risk": total,
            "commit_seal": res["commit_seal"],
        }, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_e4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({
        "oracle": r_ok["overall"], "nop": r_nop["overall"],
        "drop_e4": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "no_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
