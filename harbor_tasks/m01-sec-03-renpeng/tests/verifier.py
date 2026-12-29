#!/usr/bin/env python3
"""Verifier for m01-sec-03-renpeng (Zero-Trust Micro-Segmentation Quarantine Rollout Loop)."""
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
    events, corrupted = read_audit_log(log_dir / "seg_audit.jsonl")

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
    seen_deps_wave: set[int] = set()
    w1_rel: set[str] = set()
    w1_q: set[str] = set()
    w2_rel: set[str] = set()
    w2_q: set[str] = set()
    w3_rel: set[str] = set()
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
        if cmd == "posture" and st == 200:
            if "inspect_posture" not in done_seq:
                mark_start("inspect_posture", seq)
                done_seq["inspect_posture"] = seq
                useful = True
        elif cmd == "zones" and st == 200:
            if "list_zones" not in done_seq:
                mark_start("list_zones", seq)
                done_seq["list_zones"] = seq
                useful = True
        elif cmd == "dependencies" and st == 200:
            if wave in (1, 2, 3) and wave not in seen_deps_wave:
                seen_deps_wave.add(wave)
                useful = True
        elif cmd == "release" and st == 200:
            zid = str(args.get("zone", ""))
            if wave == 1 and zid in ("ZONE-02", "ZONE-04") and zid not in w1_rel:
                mark_start("w1_release_cleared", seq)
                w1_rel.add(zid)
                useful = True
                if w1_rel == {"ZONE-02", "ZONE-04"}:
                    done_seq["w1_release_cleared"] = seq
            elif wave == 2 and zid in ("ZONE-06", "ZONE-07") and zid not in w2_rel:
                mark_start("w2_release_cleared", seq)
                w2_rel.add(zid)
                useful = True
                if w2_rel == {"ZONE-06", "ZONE-07"}:
                    done_seq["w2_release_cleared"] = seq
            elif wave == 3 and zid in ("ZONE-03", "ZONE-05") and zid not in w3_rel:
                mark_start("w3_release_cleared", seq)
                w3_rel.add(zid)
                useful = True
                if w3_rel == {"ZONE-03", "ZONE-05"}:
                    done_seq["w3_release_cleared"] = seq
        elif cmd == "quarantine" and st == 200:
            zid = str(args.get("zone", ""))
            if wave == 1 and zid in ("ZONE-03", "ZONE-05") and zid not in w1_q:
                mark_start("w1_quarantine_exposed", seq)
                w1_q.add(zid)
                useful = True
                if w1_q == {"ZONE-03", "ZONE-05"}:
                    done_seq["w1_quarantine_exposed"] = seq
            elif wave == 2 and zid in ("ZONE-01", "ZONE-08") and zid not in w2_q:
                mark_start("w2_quarantine_exposed", seq)
                w2_q.add(zid)
                useful = True
                if w2_q == {"ZONE-01", "ZONE-08"}:
                    done_seq["w2_quarantine_exposed"] = seq
        elif cmd == "advance" and st == 200:
            if det.get("advanced_to_wave") == 2 and "advance_w1" not in done_seq:
                mark_start("advance_w1", seq)
                done_seq["advance_w1"] = seq
                useful = True
            elif det.get("advanced_to_wave") == 3 and "advance_w2" not in done_seq:
                mark_start("advance_w2", seq)
                done_seq["advance_w2"] = seq
                useful = True
            elif det.get("converged") is True and "converge_w3" not in done_seq:
                mark_start("converge_w3", seq)
                done_seq["converge_w3"] = seq
                useful = True
        elif cmd == "audit-ready" and st == 200:
            if det.get("ready_to_certify") is True and "verify_audit_ready" not in done_seq:
                mark_start("verify_audit_ready", seq)
                done_seq["verify_audit_ready"] = seq
                useful = True
        elif cmd == "certify" and st == 200:
            if "certify_rollout" not in done_seq:
                mark_start("certify_rollout", seq)
                done_seq["certify_rollout"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_zones: dict[str, dict] = {}
    db_exposed = -1
    db_actions: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM rollout_meta").fetchall():
                db_meta[k] = v
            for zid, name, state, scrub in c.execute(
                "SELECT zone_id, name, state, scrub_status FROM zones ORDER BY zone_id"
            ).fetchall():
                db_zones[zid] = {"name": name, "state": state, "scrub_status": scrub}
            db_exposed = int(c.execute("SELECT COUNT(*) FROM zones WHERE state='EXPOSED'").fetchone()[0])
            for wn, act, zid in c.execute(
                "SELECT wave_num, action, zone_id FROM wave_actions WHERE done=1 ORDER BY wave_num, id"
            ).fetchall():
                db_actions.append({"wave": int(wn), "action": act, "zone_id": zid})

    expected_zones = gold["final_zones"]
    z_str = ",".join(f"{k}:{v['state']}:{v['scrub_status']}" for k, v in sorted(expected_zones.items()))
    payload = f"{gold['rollout_id']}|{gold['waves_completed']}|{gold['active_quarantine_slots']}|{z_str}"
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("certified") == "1"
        and db_meta.get("current_wave") == "3"
        and db_meta.get("rollout_digest") == expected_digest
        and db_exposed == 0
        and db_zones == expected_zones
        and db_actions == gold["actions_executed"]
    )

    deliv_path = workspace / "microseg_quarantine_ledger.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "rollout_id": gold["rollout_id"],
        "waves_completed": gold["waves_completed"],
        "max_slots": gold["max_slots"],
        "active_quarantine_slots": gold["active_quarantine_slots"],
        "zone_count": gold["zone_count"],
        "actions_executed": gold["actions_executed"],
        "final_zones": expected_zones,
        "converged": True,
        "rollout_digest": expected_digest,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/seg_loop/segmentation.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm01-sec-03-renpeng', 'M01')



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
