#!/usr/bin/env python3
"""Verifier for m04-sec-20-fyzev."""
from __future__ import annotations
import argparse
import json
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def map_event(ev: dict) -> str | None:
    m, p, st = ev.get("method"), ev.get("path", ""), int(ev.get("status", 0))
    if st != 200:
        return None
    if m == "GET" and p == "/api/fw/firewalls":
        return "load_firewalls"
    if m == "GET" and p == "/api/fw/scoring":
        return "load_scoring"
    if m == "GET" and p.startswith("/api/fw/epoch/"):
        e = p.split("/")[-1].upper()
        if e in ("E1", "E2", "E3", "E4"):
            return f"stream_e{e[1]}"
    if m == "POST" and p.startswith("/api/fw/verify/"):
        e = p.split("/")[-1].upper()
        if e in ("E1", "E2", "E3", "E4"):
            return f"verify_e{e[1]}"
    if m == "POST" and p == "/api/fw/evaluate":
        return "evaluate_shadow"
    if m == "POST" and p == "/api/fw/policy-gate":
        return "check_policy_gate"
    if m == "POST" and p == "/api/fw/seal":
        return "seal_ledger"
    return None


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    lf = log_dir / "fw_audit.jsonl"
    events = [json.loads(ln) for ln in lf.read_text(encoding="utf-8").splitlines() if ln.strip()] if lf.exists() else []

    first_seen: dict[str, int] = {}
    valid_calls = 0
    for idx, ev in enumerate(events, start=1):
        node = map_event(ev)
        if node:
            valid_calls += 1
            first_seen.setdefault(node, idx)

    deliv = workspace / "firewall_shadow_ledger.json"
    ledger = None
    if deliv.exists():
        try:
            ledger = json.loads(deliv.read_text(encoding="utf-8"))
        except Exception:
            ledger = None
    if ledger is not None:
        first_seen["write_fw_ledger"] = len(events) + 1

    vf = state_dir / "epoch_verifications.json"
    ef = state_dir / "evaluation.json"
    gf = state_dir / "policy_gate.json"
    sf = state_dir / "ledger_seal.json"
    ver = json.loads(vf.read_text(encoding="utf-8")) if vf.exists() else {}
    evl = json.loads(ef.read_text(encoding="utf-8")) if ef.exists() else {}
    gat = json.loads(gf.read_text(encoding="utf-8")) if gf.exists() else {}
    seal = json.loads(sf.read_text(encoding="utf-8")) if sf.exists() else {}

    ta = 1.0 if (
        ledger == gt["expected_ledger"]
        and ver == gt["expected_verifications"]
        and evl == gt["expected_eval"]
        and gat == gt["expected_gate"]
        and seal == gt["expected_seal"]
    ) else 0.0

    nodes, edges = wf["nodes"], wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if ledger is not None else 0)
    eff_calls = valid_calls + (1 if ledger is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)
    return {
        "task_id": "m04-sec-20-fyzev",
        "overall": overall,
        "task_accuracy": round(ta, 6),
        "completeness": round(comp, 6),
        "order": round(order, 6),
        "focus": round(focus, 6),
        "matched_nodes": sorted(first_seen.keys()),
        "total_calls": total_calls,
    }


def _hop_ensure_trigger_report(out_dir: Path, task_id: str, module: str) -> None:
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
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/fw_stream"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()
    res = score_run(a.workspace, a.state_dir, a.log_dir)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": res["overall"],
        "task_accuracy": res["task_accuracy"],
        "completeness": res["completeness"],
        "order": res["order"],
        "focus": res["focus"],
    }
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{res['overall']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(a.out_dir, "m04-sec-20-fyzev", "M04")


if __name__ == "__main__":
    main()
