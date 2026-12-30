#!/usr/bin/env python3
"""6-case local self-check for m04-fin-12-lh."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19035
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/service/swf_stream_cli.py")


def cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ, SWF_STREAM_URL=BASE, PYTHONDONTWRITEBYTECODE="1")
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
    raise RuntimeError("swf_daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/swf_daemon.py"),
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
    mgrs = {m["manager_id"]: dict(m) for m in cli("managers")[1]["managers"]}
    terminated: set[str] = set()
    total_bytes = 0

    for p in ("P1", "P2", "P3", "P4"):
        if drop_p4 and p == "P4":
            continue
        _, payload = cli("period", p)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("classification") != "SWF_BINDING_MFN":
                continue
            mid, d = rec["manager_id"], rec["directive"]
            if d == "MFN_STEPUP":
                mgrs[mid]["rebate_bps"] += int(rec["delta_bps"])
            elif d == "AUM_REDEMPTION":
                mgrs[mid]["aum_m"] += int(rec["delta_aum_m"])
            elif d == "MANDATE_TERMINATED":
                terminated.add(mid)
            elif d == "CLAWBACK_ASSESS":
                mgrs[mid]["clawback_usd"] += int(rec["clawback_usd"])

    if not drop_p4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("period", "P9", allow_fail=True)
        cli("period", "P0", allow_fail=True)

    eligible = sorted(mid for mid in mgrs if mid not in terminated)
    gross_by_mgr = {mid: mgrs[mid]["aum_m"] * mgrs[mid]["rebate_bps"] * 100 for mid in eligible}
    net_by_mgr = {mid: gross_by_mgr[mid] - mgrs[mid]["clawback_usd"] for mid in eligible}
    gross_total = sum(gross_by_mgr.values())
    net_total = sum(net_by_mgr.values())

    _, ver = cli("verify-hurdles", "--eligible", ",".join(eligible), "--gross-rebate-usd", str(gross_total))
    _, cert = cli("certify", "--ticket", ver["ticket"], "--net-rebate-usd", str(net_total))

    if not skip_file:
        (ws / "swf_fee_rebate_audit.json").write_text(
            json.dumps({
                "task_id": "m04-fin-12-lh",
                "eligible_managers": eligible,
                "terminated_managers": sorted(terminated),
                "net_rebate_by_manager_usd": net_by_mgr,
                "gross_rebate_usd": gross_total,
                "net_rebate_usd": net_total,
                "ticket": ver["ticket"],
                "seal": cert["seal"],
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
