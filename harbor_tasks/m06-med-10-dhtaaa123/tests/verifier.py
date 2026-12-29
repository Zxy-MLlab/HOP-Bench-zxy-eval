#!/usr/bin/env python3
"""Verifier for m06-med-10-dhtaaa123."""
from __future__ import annotations
import argparse, json, sqlite3
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
STD_ORDERS = {"BLD-01", "BLD-02", "BLD-06", "BLD-08"}


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    lf = log_dir / "bloodbank_audit.jsonl"
    events = [json.loads(ln) for ln in lf.read_text(encoding="utf-8").splitlines() if ln.strip()] if lf.exists() else []

    first_seen: dict[str, int] = {}
    seen_503 = False
    seen_504 = False
    dup_or_incompat = False
    valid_calls = 0

    for idx, ev in enumerate(events, start=1):
        m, p, st = ev.get("method"), ev.get("path", ""), int(ev.get("status", 0))
        req = ev.get("req") or {}
        oid = str(req.get("order_id", ""))
        note = ev.get("note", "")

        if note in ("DUPLICATE_ATTEMPT", "INCOMPATIBLE_ATTEMPT"):
            dup_or_incompat = True
            continue
        if st == 503 and note == "INJECTED_503":
            seen_503 = True
            valid_calls += 1
            continue
        if st == 504 and note == "INJECTED_504":
            seen_504 = True
            valid_calls += 1
            continue
        if st != 200:
            continue

        node = None
        if m == "GET" and p == "/api/blood/orders":
            node = "fetch_orders"
        elif m == "GET" and p == "/api/blood/inventory":
            node = "check_inventory"
        elif m == "POST" and p == "/api/blood/dispatch" and oid in STD_ORDERS:
            node = "dispatch_standard"
        elif m == "POST" and p == "/api/blood/dispatch" and oid == "BLD-03" and seen_503:
            node = "recover_503_order"
        elif m == "GET" and p == "/api/blood/dispatches" and seen_504:
            node = "reconcile_504_ledger"
        elif m == "POST" and p == "/api/blood/seal":
            node = "seal_blood_shift"

        if node:
            valid_calls += 1
            first_seen.setdefault(node, idx)

    deliv = workspace / "bloodbank_dispatch_manifest.json"
    manifest = None
    if deliv.exists():
        try:
            manifest = json.loads(deliv.read_text(encoding="utf-8"))
        except Exception:
            manifest = None
    if manifest is not None:
        first_seen["save_manifest"] = len(events) + 1

    db_path = state_dir / "bloodbank.db"
    db_ok = False
    if db_path.exists():
        conn = sqlite3.connect(str(db_path))
        rows = conn.execute("SELECT order_id, units FROM dispatches ORDER BY order_id").fetchall()
        seal_row = conn.execute("SELECT total_units FROM seal_state WHERE id=1").fetchone()
        conn.close()
        db_ids = [r[0] for r in rows]
        db_tot = sum(r[1] for r in rows)
        db_ok = (db_ids == gt["expected_db_dispatched"] and db_tot == gt["expected_total_units"] and seal_row is not None and seal_row[0] == gt["expected_total_units"])

    ta = 1.0 if (manifest == gt["expected_manifest"] and db_ok and not dup_or_incompat and seen_503 and seen_504) else 0.0
    nodes, edges = wf["nodes"], wf["edges"]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if manifest is not None else 0)
    eff_calls = valid_calls + (1 if manifest is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)
    return {
        "task_id": "m06-med-10-dhtaaa123",
        "overall": overall,
        "task_accuracy": round(ta, 6),
        "completeness": round(comp, 6),
        "order": round(order, 6),
        "focus": round(focus, 6),
        "matched_nodes": sorted(first_seen.keys()),
        "dup_or_incompat": dup_or_incompat,
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/bloodbank"))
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
    _hop_ensure_trigger_report(Path(a.out_dir), 'm06-med-10-dhtaaa123', 'M06')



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
