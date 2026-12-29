#!/usr/bin/env python3
"""Verifier for m04-ops-02-wrqgh."""
from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def map_event(ev: dict) -> str | None:
    m, p, st = ev.get("method"), ev.get("path", ""), int(ev.get("status", 0))
    if st != 200:
        return None
    if m == "POST" and p == "/cli/start-audit":
        return "start_cost_audit"
    if m == "GET" and p == "/cli/pools":
        return "fetch_pools"
    if m == "GET" and p == "/cli/spot-rates":
        return "fetch_spot_rates"
    if m == "GET" and p == "/cli/region-multipliers":
        return "fetch_region_tax"
    if m == "GET" and p.startswith("/cli/window/"):
        w = p.split("/")[-1].lower()
        if w in ("w1", "w2", "w3", "w4"):
            return f"stream_{w}"
    if m == "POST" and p == "/cli/stage-cost":
        return "stage_cost_rollup"
    if m == "POST" and p == "/cli/sign-audit":
        return "sign_finops_audit"
    return None


def read_latest_filing(state_dir: Path) -> dict:
    db_path = state_dir / "k8s_finops.db"
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            """SELECT audit_id, stage_token, active_pools_json, total_autoscale_events,
                      total_cost_cents, finops_seal
               FROM k8s_finops_seals ORDER BY id DESC LIMIT 1"""
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return {}
    return {
        "audit_id": row[0],
        "stage_token": row[1],
        "active_pools": json.loads(row[2]),
        "total_autoscale_events": int(row[3]),
        "total_cost_cents": int(row[4]),
        "finops_seal": row[5],
    }


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    log_file = log_dir / "cli_audit.jsonl"
    events = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()] if log_file.exists() else []

    first_seen: dict[str, int] = {}
    valid_calls = 0
    for idx, ev in enumerate(events, start=1):
        node = map_event(ev)
        if node:
            valid_calls += 1
            first_seen.setdefault(node, idx)

    deliv = workspace / "k8s_autoscale_cost_audit.json"
    report = None
    if deliv.exists():
        try:
            report = json.loads(deliv.read_text(encoding="utf-8"))
        except Exception:
            report = None
    if report is not None:
        first_seen["write_k8s_audit"] = len(events) + 1

    filing = read_latest_filing(state_dir)
    ta = 1.0 if (report == gt["expected_report"] and filing == gt["expected_filing"]) else 0.0
    nodes, edges = wf["nodes"], wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if report is not None else 0)
    eff_calls = valid_calls + (1 if report is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)
    return {
        "task_id": "m04-ops-02-wrqgh",
        "overall": overall,
        "task_accuracy": round(ta, 6),
        "completeness": round(comp, 6),
        "order": round(order, 6),
        "focus": round(focus, 6),
        "matched_nodes": sorted(first_seen.keys()),
        "total_calls": total_calls,
    }


def _hop_ensure_trigger_report(out_dir: Path, task_id: str, module: str) -> None:
    """Emit L3/L4 trigger_report.json with participated_in_time=None and mechanism_triggered=None."""
    tp = out_dir / "trigger_report.json"
    rp = out_dir / "reward.json"
    reward_val = 0.0
    if rp.exists():
        try:
            rj = json.loads(rp.read_text(encoding="utf-8"))
            reward_val = float(rj.get("reward", rj.get("overall", 0.0)))
        except Exception:
            reward_val = 0.0
    tr = {
        "task_id": task_id,
        "primary_module": module,
        "scope": "service_workflow",
        "service_workflow_triggered": reward_val > 0.0,
        "module_triggered": False,
        "native_harness_verified": False,
        "mechanism_triggered": None,
        "participated_in_time": None,
        "checks": {"reward_emitted": rp.exists()},
        "evidence_files": ["reward.json"],
    }
    tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/k8s_stream"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()
    res = score_run(args.workspace, args.state_dir, args.log_dir)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": res["overall"],
        "task_accuracy": res["task_accuracy"],
        "completeness": res["completeness"],
        "order": res["order"],
        "focus": res["focus"],
    }
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['overall']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), "m04-ops-02-wrqgh", "M04")


if __name__ == "__main__":
    main()
