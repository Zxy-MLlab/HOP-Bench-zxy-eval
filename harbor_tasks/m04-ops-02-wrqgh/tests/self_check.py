#!/usr/bin/env python3
"""6-case local self-check for m04-ops-02-wrqgh."""
from __future__ import annotations
import json, os, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19048
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/bin/k8s-stream")


def guard_bin_perms() -> None:
    bin_dir = ROOT / "environment" / "bin"
    if bin_dir.is_dir():
        for p in bin_dir.iterdir():
            if p.is_file():
                try:
                    os.chmod(p, 0o755)
                except OSError:
                    pass


def cli(*args: str, allow_fail: bool = False) -> tuple[int, dict]:
    env = dict(os.environ, K8S_STREAM_URL=BASE, PYTHONDONTWRITEBYTECODE="1")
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
    raise RuntimeError("k8s_daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/k8s_daemon.py"),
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
    audit_id = cli("start-audit")[1]["audit_id"]
    pools = {p["pool_id"]: dict(p) for p in cli("pools")[1]["pools"]}
    spot_rates = cli("spot-rates")[1]["spot_rates_cents"]
    region_mults = cli("region-multipliers")[1]["region_multipliers_pct"]
    decommissioned: set[str] = set()
    total_bytes = 0

    for w in ("W1", "W2", "W3", "W4"):
        if drop_w4 and w == "W4":
            continue
        _, payload = cli("window", w)
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("tag") != "FINOPS_BINDING_ADJUSTMENT":
                continue
            pid, act = rec["pool_id"], rec["action"]
            if act in ("GPU_SURGE_BACKFILL", "SPOT_CREDIT_REBATE"):
                pools[pid]["node_hours"] += int(rec["delta_node_hours"])
            elif act == "HPA_THRASH_RECOUNT":
                pools[pid]["autoscale_events"] += int(rec["delta_autoscale_events"])
            elif act == "CLUSTER_DECOMMISSIONED":
                decommissioned.add(pid)

    if not drop_w4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        cli("window", "W9", allow_fail=True)
        cli("window", "W0", allow_fail=True)

    active = sorted(pid for pid in pools if pid not in decommissioned)
    cost_by_pool = {
        pid: (
            pools[pid]["node_hours"]
            * int(spot_rates[pools[pid]["instance_class"]])
            * int(region_mults[pools[pid]["region"]])
        ) // 100
        for pid in active
    }
    total_events = sum(pools[pid]["autoscale_events"] for pid in active)
    total_cost = sum(cost_by_pool.values())

    _, staged = cli(
        "stage-cost",
        "--audit-id", audit_id,
        "--active", ",".join(active),
        "--total-autoscale-events", str(total_events),
    )
    _, signed = cli(
        "sign-audit",
        "--stage-token", staged["stage_token"],
        "--total-cost-cents", str(total_cost),
    )

    if not skip_file:
        (ws / "k8s_autoscale_cost_audit.json").write_text(
            json.dumps({
                "task_id": "m04-ops-02-wrqgh",
                "audit_id": audit_id,
                "active_pools": active,
                "decommissioned_pools": sorted(decommissioned),
                "cost_cents_by_pool": cost_by_pool,
                "total_autoscale_events": total_events,
                "total_cost_cents": total_cost,
                "stage_token": staged["stage_token"],
                "finops_seal": signed["finops_seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    guard_bin_perms()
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
