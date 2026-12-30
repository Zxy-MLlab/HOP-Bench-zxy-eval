#!/usr/bin/env python3
"""6-case local self-check for m04-sec-03-kindness-7."""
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

PORT = 19049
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
            sys.executable, "-B", str(ROOT / "environment/service/siem_daemon.py"),
            "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld),
        ])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_q4=False, wrong_order=False, add_noise=False, skip_file=False):
    pol = api("GET", "/api/siem/policy")
    cap, pen = int(pol["suppression_cap"]), int(pol["excess_penalty"])
    tenants = {t["tenant_id"]: dict(t) for t in api("GET", "/api/siem/tenants")["tenants"]}
    offboarded: set[str] = set()
    total_bytes = 0

    def read_q(qid: str) -> list[str]:
        nonlocal total_bytes
        payload = api("GET", f"/api/siem/quarter/{qid}")
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        ids: list[str] = []
        for ev in payload["events"]:
            if ev.get("tag") != "BINDING_SUPPRESSION_DIRECTIVE":
                continue
            ids.append(ev["directive_id"])
            tid, act = ev["tenant_id"], ev["action"]
            if act in ("ADD_SUPPRESSION", "REVOKE_SUPPRESSION"):
                tenants[tid]["suppressed_rules"] += int(ev["delta_rules"])
            elif act == "ESCALATE_WEIGHT":
                tenants[tid]["rule_weight"] += int(ev["delta_weight"])
            elif act == "TENANT_OFFBOARDED":
                offboarded.add(tid)
        return ids

    q_h1 = ("Q2", "Q1") if wrong_order else ("Q1", "Q2")
    h1_ids = []
    for q in q_h1:
        h1_ids.extend(read_q(q))
    api("POST", "/api/siem/checkpoint/H1", {"quarters": ["Q1", "Q2"], "directive_ids": h1_ids})

    h2_ids = read_q("Q3")
    if not drop_q4:
        h2_ids.extend(read_q("Q4"))
    api("POST", "/api/siem/checkpoint/H2", {"quarters": ["Q3", "Q4"], "directive_ids": h2_ids})

    if not drop_q4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        api("GET", "/api/siem/quarter/Q9", ok=False)
        api("GET", "/api/siem/quarter/Q9", ok=False)

    active = sorted(tid for tid in tenants if tid not in offboarded)
    exposure = {
        tid: tenants[tid]["suppressed_rules"] * tenants[tid]["rule_weight"]
        + max(0, tenants[tid]["suppressed_rules"] - cap) * pen
        for tid in active
    }
    total = sum(exposure.values())
    api("POST", "/api/siem/reconcile", {"active_tenants": active, "offboarded_tenants": sorted(offboarded), "total_exposure": total})
    sealed = api("POST", "/api/siem/seal", {"total_exposure": total})
    if not skip_file:
        (ws / "siem_suppression_audit.json").write_text(json.dumps({
            "task_id": "m04-sec-03-kindness-7",
            "active_tenants": active,
            "offboarded_tenants": sorted(offboarded),
            "exposure_by_tenant": exposure,
            "total_exposure": total,
            "seal_token": sealed["seal_token"],
        }, indent=2) + "\n", encoding="utf-8")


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
        "drop_q4": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "no_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
