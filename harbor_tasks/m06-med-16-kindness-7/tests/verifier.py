#!/usr/bin/env python3
"""Verifier for m06-med-16-kindness-7 (Clinical Trial Randomization Drug-Kit 2PC Shipment)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

CLEAN_SITES = {"SITE-01", "SITE-02", "SITE-04", "SITE-08"}
PRE_503_SITE = "SITE-05"
POST_504_SITE = "SITE-06"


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
    events, corrupted = read_audit_log(log_dir / "rand_2pc_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    useful_flags: list[bool] = []
    reserved_clean: set[str] = set()
    shipped_clean: set[str] = set()
    duplicate_in_log = False
    ineligible_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        note = str(ev.get("note", ""))

        if st == 409 or note == "DUPLICATE_ATTEMPT":
            duplicate_in_log = True
        if note == "INELIGIBLE_ATTEMPT":
            ineligible_in_log = True

        useful = False
        if method == "GET" and path == "/api/rand/sites" and st == 200:
            if "fetch_trial_sites" not in done_seq:
                mark_start("fetch_trial_sites", seq)
                done_seq["fetch_trial_sites"] = seq
                useful = True
        elif method == "GET" and path == "/api/rand/depot-stock" and st == 200:
            if "check_depot_stock" not in done_seq:
                mark_start("check_depot_stock", seq)
                done_seq["check_depot_stock"] = seq
                useful = True
        elif method == "GET" and path == "/api/rand/cold-chain-policy" and st == 200:
            if "read_cold_chain_policy" not in done_seq:
                mark_start("read_cold_chain_policy", seq)
                done_seq["read_cold_chain_policy"] = seq
                useful = True
        elif method == "POST" and path == "/api/rand/reserve" and st == 200:
            sid = str(req.get("site_id", ""))
            if sid in CLEAN_SITES and sid not in reserved_clean:
                mark_start("reserve_clean_sites", seq)
                reserved_clean.add(sid)
                useful = True
                if reserved_clean == CLEAN_SITES:
                    done_seq["reserve_clean_sites"] = seq
            elif sid == PRE_503_SITE and "reserve_503_site" not in done_seq:
                mark_start("reserve_503_site", seq)
                done_seq["reserve_503_site"] = seq
                useful = True
            elif sid == POST_504_SITE and "reserve_504_site" not in done_seq:
                mark_start("reserve_504_site", seq)
                done_seq["reserve_504_site"] = seq
                useful = True
        elif method == "POST" and path == "/api/rand/ship":
            sid = str(req.get("site_id", ""))
            if sid in CLEAN_SITES and st == 200 and sid not in shipped_clean:
                mark_start("ship_clean_sites", seq)
                shipped_clean.add(sid)
                useful = True
                if shipped_clean == CLEAN_SITES:
                    done_seq["ship_clean_sites"] = seq
            elif sid == PRE_503_SITE and st == 503 and "hit_503_fault" not in done_seq:
                mark_start("hit_503_fault", seq)
                done_seq["hit_503_fault"] = seq
                useful = True
            elif sid == PRE_503_SITE and st == 200 and "retry_503_ship" not in done_seq:
                mark_start("retry_503_ship", seq)
                done_seq["retry_503_ship"] = seq
                useful = True
            elif sid == POST_504_SITE and st == 504 and "hit_504_fault" not in done_seq:
                mark_start("hit_504_fault", seq)
                done_seq["hit_504_fault"] = seq
                useful = True
        elif method == "GET" and path == "/api/rand/shipment-ledger" and st == 200:
            if "reconcile_504_ledger" not in done_seq:
                mark_start("reconcile_504_ledger", seq)
                done_seq["reconcile_504_ledger"] = seq
                useful = True
        elif method == "POST" and path == "/api/rand/finalize-wave" and st == 200:
            if "finalize_shipment_wave" not in done_seq:
                mark_start("finalize_shipment_wave", seq)
                done_seq["finalize_shipment_wave"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_shipped: dict[str, tuple[str, int]] = {}
    if db_path.exists():
        with sqlite3.connect(str(db_path)) as c:
            for k, v in c.execute("SELECT k, v FROM wave_meta").fetchall():
                db_meta[k] = v
            for sid, wb, kits in c.execute("SELECT site_id, waybill_id, kits_shipped FROM kit_shipments").fetchall():
                db_shipped[sid] = (wb, int(kits))

    dup_violation = duplicate_in_log or db_meta.get("duplicate_violation") == "1"
    inelig_violation = ineligible_in_log or db_meta.get("ineligible_violation") == "1"

    db_ok = (
        db_meta.get("finalized") == "1"
        and db_meta.get("gcp_wave_seal") == gold["gcp_wave_seal"]
        and sorted(db_shipped.keys()) == gold["shipped_sites"]
        and all(db_shipped[k][0] == v for k, v in gold["waybill_map"].items())
        and sum(v[1] for v in db_shipped.values()) == int(gold["total_kits_shipped"])
    )

    deliv_path = workspace / "rand_kit_shipment_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None
    deliv_ok = isinstance(deliv, dict) and deliv == gold

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and not dup_violation and not inelig_violation and not missing_nodes) else 0.0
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
        "primary_module": "M06",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "duplicate_violation": dup_violation,
        "ineligible_violation": inelig_violation,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/rand_2pc/rand_shipment.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm06-med-16-kindness-7', 'M06')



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
