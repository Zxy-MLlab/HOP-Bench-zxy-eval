#!/usr/bin/env python3
"""6-case local self-check for m04-sec-13-lh."""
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

PORT = 19054
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/bin/img-stream")


def cli(*args: str, ok: bool = True):
    env = dict(os.environ, IMG_STREAM_URL=BASE)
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
            sys.executable, "-B", str(ROOT / "environment/service/img_daemon.py"),
            "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld),
        ])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_sp4=False, wrong_order=False, add_noise=False, skip_file=False):
    pol = cli("policy")
    lweight = int(pol["layer_weight"])
    repos = {r["repo_id"]: dict(r) for r in cli("repos")["repos"]}
    archived: set[str] = set()
    seq = ("SP2", "SP1", "SP3", "SP4") if wrong_order else ("SP1", "SP2", "SP3", "SP4")
    total_bytes = 0

    for sp in seq:
        if drop_sp4 and sp == "SP4":
            continue
        payload = cli("stream-sprint", sp)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        wid = ""
        for ev in payload["events"]:
            if ev.get("tag") != "WAIVER_DIRECTIVE":
                continue
            wid = ev["waiver_id"]
            rid, act = ev["repo_id"], ev["action"]
            if act == "EXTEND_WAIVER":
                repos[rid]["waiver_days"] += int(ev["delta_days"])
            elif act == "PATCH_CRITICAL":
                repos[rid]["critical_cves"] += int(ev["delta_cves"])
            elif act == "ADD_UNPATCHED_LAYER":
                repos[rid]["unpatched_layers"] += int(ev["delta_layers"])
            elif act == "ARCHIVE_REPO":
                archived.add(rid)
        cli("ack-sprint", sp, "--waiver-id", wid)

    if not drop_sp4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("stream-sprint", "SP9", ok=False)
        cli("stream-sprint", "SP9", ok=False)

    active = sorted(rid for rid in repos if rid not in archived)
    exposure = {
        rid: repos[rid]["critical_cves"] * repos[rid]["waiver_days"] + repos[rid]["unpatched_layers"] * lweight
        for rid in active
    }
    total = sum(exposure.values())
    cli("verify-waivers", "--total", str(total), "--active", ",".join(active))
    seal = cli("seal-audit", "--total", str(total))
    if not skip_file:
        (ws / "container_waiver_audit.json").write_text(json.dumps({
            "task_id": "m04-sec-13-lh",
            "active_repos": active,
            "archived_repos": sorted(archived),
            "exposure_by_repo": exposure,
            "total_waiver_exposure": total,
            "audit_seal": seal["audit_seal"],
        }, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_sp4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({
        "oracle": r_ok["overall"], "nop": r_nop["overall"],
        "drop_sp4": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "no_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
