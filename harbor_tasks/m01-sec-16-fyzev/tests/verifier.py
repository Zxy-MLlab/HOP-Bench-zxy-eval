#!/usr/bin/env python3
"""Verifier for m01-sec-16-fyzev (Enterprise SOC Alert-Triage Queue Convergence Loop)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    rows = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return rows, True
            rows.append(obj)
        except Exception:
            return rows, True
    return rows, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "soc_audit.jsonl")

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

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    seen_q_wave: set[int] = set()
    w1_d: set[str] = set()
    w1_r: set[str] = set()
    w2_d: set[str] = set()
    w2_r: set[str] = set()
    w3_d_done = False
    w3_r_done = False
    verified_seen = False
    budget_violated = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        cmd = str(ev.get("cmd", ""))
        args = ev.get("args") or {}
        st = int(ev.get("status", 0))
        wave = int(ev.get("wave", 0))
        det = ev.get("detail") or {}
        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated = True

        useful = False
        if cmd == "shift-info" and st == 200:
            if "inspect_shift" not in done_seq:
                mark_start("inspect_shift", seq)
                done_seq["inspect_shift"] = seq
                useful = True
        elif cmd == "pods" and st == 200:
            if "list_pods" not in done_seq:
                mark_start("list_pods", seq)
                done_seq["list_pods"] = seq
                useful = True
        elif cmd == "fp-queue" and st == 200:
            if wave in (1, 2, 3) and wave not in seen_q_wave:
                seen_q_wave.add(wave)
                useful = True
        elif cmd == "dismiss-fp" and st == 200:
            fid = str(args.get("fp", ""))
            if wave == 1 and fid in ("FP-W1-01", "FP-W1-02") and fid not in w1_d:
                mark_start("w1_dismiss_fps", seq)
                w1_d.add(fid)
                useful = True
                if w1_d == {"FP-W1-01", "FP-W1-02"}:
                    done_seq["w1_dismiss_fps"] = seq
            elif wave == 2 and fid in ("FP-W2-01", "FP-W2-02") and fid not in w2_d:
                mark_start("w2_dismiss_fps", seq)
                w2_d.add(fid)
                useful = True
                if w2_d == {"FP-W2-01", "FP-W2-02"}:
                    done_seq["w2_dismiss_fps"] = seq
            elif wave == 3 and fid == "FP-W3-01" and not w3_d_done:
                mark_start("w3_dismiss_fp", seq)
                done_seq["w3_dismiss_fp"] = seq
                w3_d_done = True
                useful = True
        elif cmd == "reassign-capacity" and st == 200:
            fid = str(args.get("fp", ""))
            if wave == 1 and fid in ("FP-W1-01", "FP-W1-02") and fid not in w1_r:
                mark_start("w1_reassign_capacity", seq)
                w1_r.add(fid)
                useful = True
                if w1_r == {"FP-W1-01", "FP-W1-02"}:
                    done_seq["w1_reassign_capacity"] = seq
            elif wave == 2 and fid in ("FP-W2-01", "FP-W2-02") and fid not in w2_r:
                mark_start("w2_reassign_capacity", seq)
                w2_r.add(fid)
                useful = True
                if w2_r == {"FP-W2-01", "FP-W2-02"}:
                    done_seq["w2_reassign_capacity"] = seq
            elif wave == 3 and fid == "FP-W3-01" and not w3_r_done:
                mark_start("w3_reassign_capacity", seq)
                done_seq["w3_reassign_capacity"] = seq
                w3_r_done = True
                useful = True
        elif cmd == "advance" and st == 200:
            if det.get("advanced_to_wave") == 2 and "advance_w1" not in done_seq:
                mark_start("advance_w1", seq)
                done_seq["advance_w1"] = seq
                useful = True
            elif det.get("advanced_to_wave") == 3 and "advance_w2" not in done_seq:
                mark_start("advance_w2", seq)
                done_seq["advance_w2"] = seq
                useful = True
            elif det.get("converged") is True and "advance_w3_converge" not in done_seq:
                mark_start("advance_w3_converge", seq)
                done_seq["advance_w3_converge"] = seq
                useful = True
        elif cmd == "verify-queue" and st == 200:
            if not verified_seen and det.get("ready_to_close") is True:
                verified_seen = True
                useful = True
        elif cmd == "close-shift" and st == 200:
            if "close_shift" not in done_seq:
                mark_start("close_shift", seq)
                done_seq["close_shift"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_pods: dict[str, dict] = {}
    db_imbalanced = -1
    db_unresolved = -1
    db_cap_sum = -1
    db_reassignments: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM soc_meta").fetchall():
                db_meta[k] = v
            for pid, cap, al in c.execute(
                "SELECT pod_id, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id"
            ).fetchall():
                db_pods[pid] = {"analyst_capacity": int(cap), "active_alerts": int(al)}
            db_imbalanced = int(c.execute("SELECT COUNT(*) FROM soc_pods WHERE active_alerts != analyst_capacity").fetchone()[0])
            db_unresolved = int(c.execute("SELECT COUNT(*) FROM fp_bulletins WHERE status != 'REASSIGNED'").fetchone()[0])
            db_cap_sum = int(c.execute("SELECT SUM(analyst_capacity) FROM soc_pods").fetchone()[0])
            for wn, fid, fp, tp, sl in c.execute(
                "SELECT wave_num, fp_id, from_pod, to_pod, slots FROM capacity_reassignments ORDER BY wave_num, fp_id"
            ).fetchall():
                db_reassignments.append({
                    "wave": int(wn),
                    "fp_id": fid,
                    "from_pod": fp,
                    "to_pod": tp,
                    "slots": int(sl),
                })

    expected_pods = gold["final_pods"]
    payload = f"{gold['shift_id']}|{gold['waves_completed']}|" + ",".join(
        f"{pid}:{v['analyst_capacity']}:{v['active_alerts']}" for pid, v in sorted(expected_pods.items())
    )
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("closed") == "1"
        and db_meta.get("current_wave") == "3"
        and db_meta.get("shift_digest") == expected_digest
        and db_imbalanced == 0
        and db_unresolved == 0
        and db_cap_sum == int(gold["total_capacity"])
        and db_pods == expected_pods
        and db_reassignments == gold["reassignments_executed"]
    )

    deliv_path = workspace / "soc_triage_convergence.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "shift_id": gold["shift_id"],
        "waves_completed": gold["waves_completed"],
        "total_capacity": gold["total_capacity"],
        "reassignments_executed": gold["reassignments_executed"],
        "final_pods": expected_pods,
        "converged": True,
        "shift_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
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
        "calls_used": calls_used,
        "call_budget": gold["call_budget"],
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/soc_loop/soc_triage.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm01-sec-16-fyzev', 'M01')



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
