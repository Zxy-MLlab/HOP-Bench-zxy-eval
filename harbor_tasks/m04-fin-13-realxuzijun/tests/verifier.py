#!/usr/bin/env python3
"""Verifier for m04-fin-13-realxuzijun."""
from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent


def map_event(ev: dict) -> str | None:
    m, p, st = ev.get("method"), ev.get("path", ""), int(ev.get("status", 0))
    if st != 200:
        return None
    if m == "GET" and p == "/api/imb/accounts":
        return "fetch_accounts"
    if m == "GET" and p == "/api/imb/haircuts":
        return "fetch_haircuts"
    if m == "GET" and p.startswith("/api/imb/windows/"):
        w = p.split("/")[-1].lower()
        if w in ("w1", "w2", "w3", "w4"):
            return f"stream_{w}"
    if m == "POST" and p == "/api/imb/check":
        return "commit_buffer_check"
    if m == "POST" and p == "/api/imb/seal":
        return "seal_margin_ledger"
    return None


def read_latest_seal(state_dir: Path) -> dict:
    db_path = state_dir / "margin_ledger.db"
    if not db_path.exists():
        return {}
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT check_id, active_accounts_json, shortfall_accounts_json, net_system_buffer_k, seal FROM margin_seals ORDER BY id DESC LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return {}
    return {
        "check_id": row[0],
        "active_accounts": json.loads(row[1]),
        "shortfall_accounts": json.loads(row[2]),
        "net_system_buffer_k": int(row[3]),
        "seal": row[4],
    }


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    log_file = log_dir / "http_audit.jsonl"
    events = [json.loads(ln) for ln in log_file.read_text(encoding="utf-8").splitlines() if ln.strip()] if log_file.exists() else []

    first_seen: dict[str, int] = {}
    valid_calls = 0
    for idx, ev in enumerate(events, start=1):
        node = map_event(ev)
        if node:
            valid_calls += 1
            first_seen.setdefault(node, idx)

    deliv = workspace / "intraday_margin_buffer.json"
    report = None
    if deliv.exists():
        try:
            report = json.loads(deliv.read_text(encoding="utf-8"))
        except Exception:
            report = None
    if report is not None:
        first_seen["write_margin_deliverable"] = len(events) + 1

    sealed = read_latest_seal(state_dir)
    ta = 1.0 if (report == gt["expected_report"] and sealed == gt["expected_seal"]) else 0.0
    nodes, edges = wf["nodes"], wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if report is not None else 0)
    eff_calls = valid_calls + (1 if report is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)
    return {
        "task_id": "m04-fin-13-realxuzijun",
        "overall": overall,
        "task_accuracy": round(ta, 6),
        "completeness": round(comp, 6),
        "order": round(order, 6),
        "focus": round(focus, 6),
        "matched_nodes": sorted(first_seen.keys()),
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/imb_stream"))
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
    _hop_ensure_trigger_report(Path(args.out_dir), 'm04-fin-13-realxuzijun', 'M04')



def _hop_ensure_trigger_report(out_dir: Path, task_id: str, module: str) -> None:
    """Ensure L3/L4 trigger_report.json with participated_in_time is emitted."""
    tp = out_dir / "trigger_report.json"
    rp = out_dir / "reward.json"
    reward_val = 0.0
    if rp.exists():
        try:
            rj = json.loads(rp.read_text(encoding="utf-8"))
            reward_val = float(rj.get("reward", rj.get("overall", 0.0)))
        except Exception:
            reward_val = 0.0
    if tp.exists():
        try:
            tr = json.loads(tp.read_text(encoding="utf-8"))
        except Exception:
            tr = {}
        tr.setdefault("task_id", task_id)
        tr.setdefault("primary_module", module)
        tr.setdefault("scope", "service_workflow")
        tr.setdefault("service_workflow_triggered", reward_val > 0.0)
        tr.setdefault("module_triggered", False)
        tr.setdefault("native_harness_verified", False)
        tr.setdefault("mechanism_triggered", None)
        tr.setdefault("participated_in_time", None)
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")
    else:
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


if __name__ == "__main__":
    main()
