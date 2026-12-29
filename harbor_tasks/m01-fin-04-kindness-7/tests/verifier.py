#!/usr/bin/env python3
"""Verifier for m01-fin-04-kindness-7 (Interbank Liquidity Corridor Quota Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return events, True
            events.append(obj)
        except Exception:
            return events, True
    return events, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "corridor_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    done_seq: dict[str, int] = {}
    seen_reads: set[str] = set()
    useful_flags: list[bool] = []
    budget_violations = 0

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        wb = int(ev.get("wave_before", 0))
        req = ev.get("req") or {}
        resp = ev.get("resp_summary") or {}

        if st == 429:
            budget_violations += 1

        useful = False
        if m == "GET" and path == "/api/corridor/config" and st == 200:
            if "load_corridor_config" not in done_seq:
                done_seq["load_corridor_config"] = seq
                useful = True
        elif m == "GET" and path == "/api/corridor/banks" and st == 200:
            bk = f"banks_w{wb}"
            if bk not in seen_reads:
                seen_reads.add(bk)
                useful = True
            if wb == 1 and "fetch_w1_banks" not in done_seq:
                done_seq["fetch_w1_banks"] = seq
        elif m == "GET" and path == "/api/corridor/recalls" and st == 200:
            rk = f"recalls_w{wb}"
            if rk not in seen_reads:
                seen_reads.add(rk)
                useful = True
            if wb == 2 and "fetch_w2_recalls" not in done_seq:
                done_seq["fetch_w2_recalls"] = seq
        elif m == "POST" and path == "/api/corridor/quotas" and st == 200:
            w = int(req.get("wave", 0))
            node = {1: "apply_w1_quotas", 2: "apply_w2_quotas", 3: "apply_w3_quotas"}.get(w)
            if node and node not in done_seq:
                done_seq[node] = seq
                useful = True
        elif m == "POST" and path == "/api/corridor/waves/advance" and st == 200:
            if wb == 1 and "advance_to_w2" not in done_seq:
                done_seq["advance_to_w2"] = seq
                useful = True
            elif wb == 2 and "advance_to_w3" not in done_seq:
                done_seq["advance_to_w3"] = seq
                useful = True
            elif wb == 3 and resp.get("converged") is True and "adv_converge" not in seen_reads:
                seen_reads.add("adv_converge")
                useful = True
        elif m == "POST" and path == "/api/corridor/seal" and st == 200:
            if "seal_corridor" not in done_seq:
                done_seq["seal_corridor"] = seq
                useful = True

        useful_flags.append(useful)

    # DB verification
    db_state: dict[str, str] = {}
    db_quotas: dict[str, int] = {}
    db_waves: dict[int, dict[str, int]] = {}
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM corridor_state").fetchall():
                db_state[k] = v
            for bid, alloc in c.execute("SELECT bank_id, allocated_m FROM regional_banks").fetchall():
                db_quotas[bid] = int(alloc)
            for wn, qj in c.execute("SELECT wave_num, quotas_json FROM wave_quotas").fetchall():
                db_waves[int(wn)] = json.loads(qj)

    expected_payload = (
        f"{gold['corridor_id']}|{gold['final_ceiling_m']}|{gold['residual_cap_m']}|"
        f"{','.join(gold['recalled_banks'])}|{','.join(gold['promoted_banks'])}|"
        f"{json.dumps(gold['final_quotas_m'], sort_keys=True)}"
    )
    expected_digest = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    call_count = int(db_state.get("call_count", "0"))
    budget_ok = (
        budget_violations == 0
        and db_state.get("budget_exceeded") == "0"
        and call_count <= int(gold["call_budget"])
        and len(events) <= int(gold["call_budget"])
    )
    db_ok = (
        db_state.get("converged") == "1"
        and db_state.get("sealed") == "1"
        and db_state.get("residual_cap_m") == "0"
        and db_state.get("corridor_seal_digest") == expected_digest
        and db_quotas == gold["final_quotas_m"]
        and db_waves.get(1) == gold["wave1_quotas_m"]
        and db_waves.get(2) == gold["wave2_quotas_m"]
        and db_waves.get(3) == gold["final_quotas_m"]
    )

    deliv_path = workspace / "corridor_convergence_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "corridor_id": gold["corridor_id"],
        "waves_settled": gold["waves_settled"],
        "final_ceiling_m": gold["final_ceiling_m"],
        "residual_cap_m": gold["residual_cap_m"],
        "recalled_banks": gold["recalled_banks"],
        "promoted_banks": gold["promoted_banks"],
        "final_quotas_m": gold["final_quotas_m"],
        "converged": True,
        "sealed": True,
        "corridor_seal_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in done_seq or done_seq[u] >= done_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and len(missing_nodes) == 0) else 0.0
    comp = round((len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"]), 6)
    order = round((len(flow["edges"]) - len(failed_edges)) / len(flow["edges"]), 6)
    focus = round(sum(1 for x in useful_flags if x) / len(useful_flags), 6) if useful_flags else 0.0
    overall = round((ta + comp + order + focus) / 4.0, 6)

    reward = {
        "reward": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
    }
    report = {
        "task_id": flow["task_id"],
        "primary_module": "M01",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "budget_ok": budget_ok,
        "call_count": call_count,
        "call_budget": gold["call_budget"],
        "budget_violations": budget_violations,
        "missing_nodes": missing_nodes,
        "failed_edges": failed_edges,
        "total_calls": len(useful_flags),
        "useful_calls": sum(1 for x in useful_flags if x),
        **reward,
    }
    return reward, report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/corridor_loop/corridor.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(args.out_dir), 'm01-fin-04-kindness-7', 'M01')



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
