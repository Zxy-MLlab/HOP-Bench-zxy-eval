#!/usr/bin/env python3
"""Verifier for m01-med-07-fyzev (Pediatric Vaccine Cold-Chain Quota Rebalancing Loop)."""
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
    events, corrupted = read_audit_log(log_dir / "vax_audit.jsonl")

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
    seen_exc_round: set[int] = set()
    r1_q: set[str] = set()
    r1_r: set[str] = set()
    r2_q: set[str] = set()
    r2_r: set[str] = set()
    r3_q_done = False
    r3_r_done = False
    verified_seen = False
    budget_violated_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        cmd = str(ev.get("cmd", ""))
        args = ev.get("args") or {}
        st = int(ev.get("status", 0))
        rnd = int(ev.get("round", 0))
        det = ev.get("detail") or {}
        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated_in_log = True

        useful = False
        if cmd == "campaign-info" and st == 200:
            if "inspect_campaign" not in done_seq:
                mark_start("inspect_campaign", seq)
                done_seq["inspect_campaign"] = seq
                useful = True
        elif cmd == "clinics" and st == 200:
            if "list_clinics" not in done_seq:
                mark_start("list_clinics", seq)
                done_seq["list_clinics"] = seq
                useful = True
        elif cmd == "excursions" and st == 200:
            if rnd in (1, 2, 3) and rnd not in seen_exc_round:
                seen_exc_round.add(rnd)
                useful = True
        elif cmd == "quarantine-lot" and st == 200:
            eid = str(args.get("excursion", ""))
            if rnd == 1 and eid in ("EXC-R1-01", "EXC-R1-02") and eid not in r1_q:
                mark_start("r1_quarantine_lots", seq)
                r1_q.add(eid)
                useful = True
                if r1_q == {"EXC-R1-01", "EXC-R1-02"}:
                    done_seq["r1_quarantine_lots"] = seq
            elif rnd == 2 and eid in ("EXC-R2-01", "EXC-R2-02") and eid not in r2_q:
                mark_start("r2_quarantine_lots", seq)
                r2_q.add(eid)
                useful = True
                if r2_q == {"EXC-R2-01", "EXC-R2-02"}:
                    done_seq["r2_quarantine_lots"] = seq
            elif rnd == 3 and eid == "EXC-R3-01" and not r3_q_done:
                mark_start("r3_quarantine_and_rebalance", seq)
                r3_q_done = True
                useful = True
        elif cmd == "rebalance" and st == 200:
            eid = str(args.get("excursion", ""))
            if rnd == 1 and eid in ("EXC-R1-01", "EXC-R1-02") and eid not in r1_r:
                mark_start("r1_rebalance_doses", seq)
                r1_r.add(eid)
                useful = True
                if r1_r == {"EXC-R1-01", "EXC-R1-02"}:
                    done_seq["r1_rebalance_doses"] = seq
            elif rnd == 2 and eid in ("EXC-R2-01", "EXC-R2-02") and eid not in r2_r:
                mark_start("r2_rebalance_doses", seq)
                r2_r.add(eid)
                useful = True
                if r2_r == {"EXC-R2-01", "EXC-R2-02"}:
                    done_seq["r2_rebalance_doses"] = seq
            elif rnd == 3 and eid == "EXC-R3-01" and not r3_r_done:
                mark_start("r3_quarantine_and_rebalance", seq)
                r3_r_done = True
                useful = True
                if r3_q_done:
                    done_seq["r3_quarantine_and_rebalance"] = seq
        elif cmd == "advance" and st == 200:
            if det.get("advanced_to_round") == 2 and "advance_r1" not in done_seq:
                mark_start("advance_r1", seq)
                done_seq["advance_r1"] = seq
                useful = True
            elif det.get("advanced_to_round") == 3 and "advance_r2" not in done_seq:
                mark_start("advance_r2", seq)
                done_seq["advance_r2"] = seq
                useful = True
            elif det.get("converged") is True and "advance_r3_converge" not in done_seq:
                mark_start("advance_r3_converge", seq)
                done_seq["advance_r3_converge"] = seq
                useful = True
        elif cmd == "verify-coldchain" and st == 200:
            if not verified_seen and det.get("ready_to_seal") is True:
                verified_seen = True
                useful = True
        elif cmd == "seal-quota" and st == 200:
            if "seal_coldchain_quota" not in done_seq:
                mark_start("seal_coldchain_quota", seq)
                done_seq["seal_coldchain_quota"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_inv: dict[str, dict] = {}
    db_shortfalls = -1
    db_unresolved = -1
    db_rebs: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM campaign_meta").fetchall():
                db_meta[k] = v
            for cid, tgt, usb, rec in c.execute(
                "SELECT clinic_id, target_doses, usable_doses, recalled_doses FROM clinics ORDER BY clinic_id"
            ).fetchall():
                db_inv[cid] = {"target_doses": int(tgt), "usable_doses": int(usb), "recalled_doses": int(rec)}
            db_shortfalls = int(c.execute("SELECT COUNT(*) FROM clinics WHERE usable_doses < target_doses").fetchone()[0])
            db_unresolved = int(c.execute("SELECT COUNT(*) FROM excursions WHERE status != 'REBALANCED'").fetchone()[0])
            for rn, eid, fc, tc, ds in c.execute(
                "SELECT round_num, excursion_id, from_clinic, to_clinic, doses FROM rebalances ORDER BY round_num, excursion_id"
            ).fetchall():
                db_rebs.append({
                    "round": int(rn),
                    "excursion_id": eid,
                    "from_clinic": fc,
                    "to_clinic": tc,
                    "doses": int(ds),
                })

    expected_inv = gold["final_inventory"]
    payload = f"{gold['campaign_id']}|{gold['rounds_completed']}|" + ",".join(
        f"{cid}:{v['target_doses']}:{v['usable_doses']}:{v['recalled_doses']}" for cid, v in sorted(expected_inv.items())
    )
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated_in_log) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("sealed") == "1"
        and db_meta.get("current_round") == "3"
        and db_meta.get("coldchain_digest") == expected_digest
        and db_shortfalls == 0
        and db_unresolved == 0
        and db_inv == expected_inv
        and db_rebs == gold["rebalances_applied"]
    )

    deliv_path = workspace / "vaccine_quota_reconciliation.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "campaign_id": gold["campaign_id"],
        "rounds_completed": gold["rounds_completed"],
        "clinics_managed": gold["clinics_managed"],
        "rebalances_applied": gold["rebalances_applied"],
        "final_inventory": expected_inv,
        "converged": True,
        "coldchain_digest": expected_digest,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/vax_loop/coldchain.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm01-med-07-fyzev', 'M01')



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
