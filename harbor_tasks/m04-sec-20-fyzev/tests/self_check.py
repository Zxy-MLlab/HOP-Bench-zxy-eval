#!/usr/bin/env python3
"""6-case local self-check for m04-sec-20-fyzev."""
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

PORT = 19058
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/bin/fw-stream")


def cli(*args: str, ok: bool = True):
    env = dict(os.environ, FW_STREAM_URL=BASE)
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
            sys.executable, "-B", str(ROOT / "environment/service/fw_daemon.py"),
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
    fws = {f["firewall_id"]: dict(f) for f in cli("firewalls")["firewalls"]}
    scoring = cli("scoring")
    apen = int(scoring["any_any_penalty"])
    decomm: set[str] = set()
    seq = ("E2", "E1", "E3", "E4") if wrong_order else ("E1", "E2", "E3", "E4")
    total_bytes = 0

    for eid in seq:
        if drop_e4 and eid == "E4":
            continue
        payload = cli("stream-epoch", eid)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        aid = ""
        for hit in payload["hits"]:
            if hit.get("tag") != "FIREWALL_RULE_AMENDMENT":
                continue
            aid = hit["amendment_id"]
            fid, act = hit["firewall_id"], hit["action"]
            if act == "PRUNE_SHADOW_RULES":
                fws[fid]["shadow_rules"] += int(hit["delta_shadow"])
            elif act == "FLAG_ANY_ANY_HIT":
                fws[fid]["any_any_hits"] += int(hit["delta_any_any"])
            elif act == "PROMOTE_ZONE_WEIGHT":
                fws[fid]["zone_weight"] += int(hit["delta_weight"])
            elif act == "DECOMMISSION_FIREWALL":
                decomm.add(fid)
        cli("verify-epoch", eid, "--amendment-id", aid)

    if not drop_e4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("stream-epoch", "E9", ok=False)
        cli("stream-epoch", "E9", ok=False)

    active = sorted(fid for fid in fws if fid not in decomm)
    risk = {
        fid: fws[fid]["shadow_rules"] * fws[fid]["zone_weight"] + fws[fid]["any_any_hits"] * apen
        for fid in active
    }
    total = sum(risk.values())
    cli("evaluate", "--total", str(total))
    cli("policy-gate", "--active", ",".join(active), "--decommissioned", ",".join(sorted(decomm)))
    seal = cli("seal", "--total", str(total))
    if not skip_file:
        (ws / "firewall_shadow_ledger.json").write_text(json.dumps({
            "task_id": "m04-sec-20-fyzev",
            "active_firewalls": active,
            "decommissioned_firewalls": sorted(decomm),
            "shadow_risk_by_firewall": risk,
            "total_shadow_risk": total,
            "ledger_seal": seal["ledger_seal"],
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
