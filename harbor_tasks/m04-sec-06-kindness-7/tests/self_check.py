#!/usr/bin/env python3
"""6-case local self-check for m04-sec-06-kindness-7."""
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

PORT = 19050
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/bin/iam-stream")


def cli(*args: str, ok: bool = True):
    env = dict(os.environ, IAM_STREAM_URL=BASE)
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
            sys.executable, "-B", str(ROOT / "environment/service/iam_daemon.py"),
            "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld),
        ])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_c4=False, wrong_order=False, add_noise=False, skip_file=False):
    pol = cli("describe-policy")
    mfa_wt = int(pol["mfa_exemption_weight"])
    ous = {o["ou_id"]: dict(o) for o in cli("list-ous")["ous"]}
    archived: set[str] = set()
    seq = ("C2", "C1", "C3", "C4") if wrong_order else ("C1", "C2", "C3", "C4")
    total_bytes = 0

    for cid in seq:
        if drop_c4 and cid == "C4":
            continue
        payload = cli("fetch-cycle", cid)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        mandate_id = ""
        for rec in payload["records"]:
            if rec.get("tag") != "IAM_HYGIENE_MANDATE":
                continue
            mandate_id = rec["mandate_id"]
            oid, act = rec["ou_id"], rec["action"]
            if act == "ROTATE_KEYS":
                ous[oid]["stale_keys"] += int(rec["delta_keys"])
            elif act == "GRANT_EXEMPTION":
                ous[oid]["mfa_exempt"] += int(rec["delta_mfa_exempt"])
            elif act == "PRIVILEGE_CREEP":
                ous[oid]["priv_factor"] += int(rec["delta_priv"])
            elif act == "OU_ARCHIVED":
                archived.add(oid)
        cli("ack-cycle", cid, "--mandate-id", mandate_id)

    if not drop_c4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("fetch-cycle", "C9", ok=False)
        cli("fetch-cycle", "C9", ok=False)

    active = sorted(oid for oid in ous if oid not in archived)
    debt = {
        oid: ous[oid]["stale_keys"] * ous[oid]["priv_factor"] + ous[oid]["mfa_exempt"] * mfa_wt
        for oid in active
    }
    total = sum(debt.values())
    sealed = cli("seal-hygiene", "--total", str(total), "--active", ",".join(active))
    if not skip_file:
        (ws / "iam_hygiene_archive.json").write_text(json.dumps({
            "task_id": "m04-sec-06-kindness-7",
            "active_ous": active,
            "archived_ous": sorted(archived),
            "debt_by_ou": debt,
            "total_hygiene_debt": total,
            "archive_seal": sealed["archive_seal"],
        }, indent=2) + "\n", encoding="utf-8")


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
        "drop_c4": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "no_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
