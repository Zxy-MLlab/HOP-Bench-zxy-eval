#!/usr/bin/env python3
"""Verifier for m04-sec-17-kindness-7."""
from __future__ import annotations
import argparse
import json
import sqlite3
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def map_event(ev: dict) -> str | None:
    m, p, st = ev.get("method"), ev.get("path", ""), int(ev.get("status", 0))
    if st != 200:
        return None
    if m == "GET" and p == "/api/edr/fleets":
        return "load_fleets"
    if m == "GET" and p == "/api/edr/weights":
        return "load_weights"
    if m == "GET" and p.startswith("/api/edr/window/"):
        w = p.split("/")[-1].upper()
        if w in ("W1", "W2", "W3", "W4"):
            return f"stream_w{w[1]}"
    if m == "POST" and p.startswith("/api/edr/record/"):
        w = p.split("/")[-1].upper()
        if w in ("W1", "W2", "W3", "W4"):
            return f"record_w{w[1]}"
    if m == "POST" and p == "/api/edr/reconcile":
        return "reconcile_posture"
    if m == "POST" and p == "/api/edr/sign":
        return "sign_reconciliation"
    return None


def read_db(db_path: Path) -> dict:
    if not db_path.exists():
        return {}
    out: dict = {"records": {}}
    conn = sqlite3.connect(db_path)
    try:
        for wid, did in conn.execute("SELECT window_id, directive_id FROM window_records"):
            out["records"][wid] = did
        rec = conn.execute(
            "SELECT active_json, quarantined_json, total_drift FROM reconciliations ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if rec:
            out["active_fleets"] = json.loads(rec[0])
            out["quarantined_fleets"] = json.loads(rec[1])
            out["total_drift_index"] = int(rec[2])
        seal = conn.execute(
            "SELECT total_drift, posture_seal FROM posture_seals ORDER BY id DESC LIMIT 1"
        ).fetchone()
        if seal:
            out["seal_total"] = int(seal[0])
            out["posture_seal"] = seal[1]
    finally:
        conn.close()
    return out


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    lf = log_dir / "edr_audit.jsonl"
    events = [json.loads(ln) for ln in lf.read_text(encoding="utf-8").splitlines() if ln.strip()] if lf.exists() else []

    first_seen: dict[str, int] = {}
    valid_calls = 0
    for idx, ev in enumerate(events, start=1):
        node = map_event(ev)
        if node:
            valid_calls += 1
            first_seen.setdefault(node, idx)

    deliv = workspace / "edr_posture_reconciliation.json"
    report = None
    if deliv.exists():
        try:
            report = json.loads(deliv.read_text(encoding="utf-8"))
        except Exception:
            report = None
    if report is not None:
        first_seen["publish_edr_report"] = len(events) + 1

    db = read_db(state_dir / "edr_posture.db")
    ta = 1.0 if (report == gt["expected_report"] and db == gt["expected_db"]) else 0.0

    nodes, edges = wf["nodes"], wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if report is not None else 0)
    eff_calls = valid_calls + (1 if report is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)
    return {
        "task_id": "m04-sec-17-kindness-7",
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
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/edr_stream"))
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
    _hop_ensure_trigger_report(a.out_dir, "m04-sec-17-kindness-7", "M04")


if __name__ == "__main__":
    main()
