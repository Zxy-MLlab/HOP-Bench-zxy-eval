#!/usr/bin/env python3
"""6-case local self-check for m04-fin-10-fyzev."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19033
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/service/sn_archive_cli.py")


def cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ, SN_ARCHIVE_URL=BASE, PYTHONDONTWRITEBYTECODE="1")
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
    raise RuntimeError("sn_daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/sn_daemon.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_b4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        cli("stream", "B1")
    notes = {n["note_id"]: dict(n) for n in cli("catalog")[1]["notes"]}
    fx = cli("fx-fixes")[1]["usd_per_1000_local"]
    ko: set[str] = set()
    total_bytes = 0

    for b in ("B1", "B2", "B3", "B4"):
        if drop_b4 and b == "B4":
            continue
        _, payload = cli("stream", b)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("record_type") != "COUPON_RESET_DIRECTIVE":
                continue
            nid, rule = rec["note_id"], rec["rule"]
            if rule in ("STEP_UP", "STEP_DOWN"):
                notes[nid]["coupon_bps"] += int(rec["delta_bps"])
            elif rule == "PRINCIPAL_AMORTIZE":
                notes[nid]["principal_k"] += int(rec["delta_principal_k"])
            elif rule == "BARRIER_KNOCKOUT":
                ko.add(nid)

    if not drop_b4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("stream", "B9", allow_fail=True)
        cli("stream", "B0", allow_fail=True)

    active = sorted(nid for nid in notes if nid not in ko)
    coupons = {
        nid: (notes[nid]["principal_k"] * notes[nid]["coupon_bps"] * fx[notes[nid]["ccy"]]) // 10000
        for nid in active
    }
    total = sum(coupons.values())
    _, sealed = cli("seal", "--active-notes", ",".join(active), "--total-coupon-usd", str(total))

    if not skip_file:
        (ws / "structured_note_resets.json").write_text(
            json.dumps({
                "task_id": "m04-fin-10-fyzev",
                "active_notes": active,
                "knocked_out_notes": sorted(ko),
                "coupon_usd_by_note": coupons,
                "total_coupon_usd": total,
                "seal": sealed["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_b4=True))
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
