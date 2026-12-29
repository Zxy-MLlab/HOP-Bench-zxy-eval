#!/usr/bin/env python3
"""Verifier for m01-sec-03-kindness-7 (Multi-Region Firewall Token-Bucket Convergence Loop)."""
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
    events, corrupted = read_audit_log(log_dir / "fw_bucket_audit.jsonl")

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
    seen_wave_orders: set[int] = set()
    w1_cb: set[str] = set()
    w1_bs: set[str] = set()
    w2_cb: set[str] = set()
    w2_bs: set[str] = set()
    w3_cb_done = False
    w3_bs_done = False
    readiness_seen = False
    budget_violated = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        wave = int(ev.get("wave", 0))
        resp = ev.get("resp") or {}
        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated = True

        useful = False
        parts = [p for p in path.split("/") if p]
        if method == "GET" and path == "/api/v1/policy" and st == 200:
            if "fetch_policy" not in done_seq:
                mark_start("fetch_policy", seq)
                done_seq["fetch_policy"] = seq
                useful = True
        elif method == "GET" and path == "/api/v1/gateways" and st == 200:
            if "list_gateways" not in done_seq:
                mark_start("list_gateways", seq)
                done_seq["list_gateways"] = seq
                useful = True
        elif method == "GET" and path == "/api/v1/waves/current" and st == 200:
            if wave in (1, 2, 3) and wave not in seen_wave_orders:
                seen_wave_orders.add(wave)
                useful = True
        elif method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "gateways"] and parts[4] == "clawback" and st == 200:
            gw = parts[3]
            if wave == 1 and gw in ("GW-US-W2", "GW-EU-W1") and gw not in w1_cb:
                mark_start("w1_clawback", seq)
                w1_cb.add(gw)
                useful = True
                if w1_cb == {"GW-US-W2", "GW-EU-W1"}:
                    done_seq["w1_clawback"] = seq
            elif wave == 2 and gw in ("GW-US-E1", "GW-EU-C1") and gw not in w2_cb:
                mark_start("w2_clawback", seq)
                w2_cb.add(gw)
                useful = True
                if w2_cb == {"GW-US-E1", "GW-EU-C1"}:
                    done_seq["w2_clawback"] = seq
            elif wave == 3 and gw == "GW-AP-NE1" and not w3_cb_done:
                mark_start("w3_rebalance", seq)
                w3_cb_done = True
                useful = True
                if w3_cb_done and w3_bs_done:
                    done_seq["w3_rebalance"] = seq
        elif method == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "gateways"] and parts[4] == "boost" and st == 200:
            gw = parts[3]
            if wave == 1 and gw in ("GW-EU-C1", "GW-AP-NE1") and gw not in w1_bs:
                mark_start("w1_boost", seq)
                w1_bs.add(gw)
                useful = True
                if w1_bs == {"GW-EU-C1", "GW-AP-NE1"}:
                    done_seq["w1_boost"] = seq
            elif wave == 2 and gw in ("GW-SA-E1", "GW-AP-SE1") and gw not in w2_bs:
                mark_start("w2_boost", seq)
                w2_bs.add(gw)
                useful = True
                if w2_bs == {"GW-SA-E1", "GW-AP-SE1"}:
                    done_seq["w2_boost"] = seq
            elif wave == 3 and gw == "GW-ME-C1" and not w3_bs_done:
                mark_start("w3_rebalance", seq)
                w3_bs_done = True
                useful = True
                if w3_cb_done and w3_bs_done:
                    done_seq["w3_rebalance"] = seq
        elif method == "POST" and path == "/api/v1/waves/advance" and st == 200:
            if resp.get("advanced_to_wave") == 2 and "advance_w1" not in done_seq:
                mark_start("advance_w1", seq)
                done_seq["advance_w1"] = seq
                useful = True
            elif resp.get("advanced_to_wave") == 3 and "advance_w2" not in done_seq:
                mark_start("advance_w2", seq)
                done_seq["advance_w2"] = seq
                useful = True
            elif resp.get("converged") is True and "converge_w3" not in done_seq:
                mark_start("converge_w3", seq)
                done_seq["converge_w3"] = seq
                useful = True
        elif method == "GET" and path == "/api/v1/policy/readiness" and st == 200:
            if not readiness_seen and resp.get("ready_to_commit") is True:
                readiness_seen = True
                useful = True
        elif method == "POST" and path == "/api/v1/policy/commit" and st == 200:
            if "commit_policy" not in done_seq:
                mark_start("commit_policy", seq)
                done_seq["commit_policy"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_buckets: dict[str, dict] = {}
    db_throttling = -1
    db_adj: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM policy_meta").fetchall():
                db_meta[k] = v
            for gid, reg, bkt, dem in c.execute(
                "SELECT gateway_id, region, bucket_krps, demand_krps FROM gateways ORDER BY gateway_id"
            ).fetchall():
                db_buckets[gid] = {"region": reg, "bucket_krps": int(bkt), "demand_krps": int(dem)}
            db_throttling = int(c.execute("SELECT COUNT(*) FROM gateways WHERE bucket_krps < demand_krps").fetchone()[0])
            for wn, op, gid, krps in c.execute(
                "SELECT wave_num, op, gateway_id, krps FROM wave_orders WHERE applied=1 ORDER BY wave_num, id"
            ).fetchall():
                db_adj.append({"wave": int(wn), "op": op, "gateway_id": gid, "krps": int(krps)})

    expected_buckets = gold["final_buckets"]
    b_str = ",".join(f"{k}:{v['bucket_krps']}/{v['demand_krps']}" for k, v in sorted(expected_buckets.items()))
    payload = f"{gold['rollout_id']}|{gold['waves_completed']}|{gold['reserve_krps']}|{b_str}"
    expected_checksum = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("committed") == "1"
        and db_meta.get("current_wave") == "3"
        and db_meta.get("reserve_krps") == str(gold["reserve_krps"])
        and db_meta.get("policy_checksum") == expected_checksum
        and db_throttling == 0
        and db_buckets == expected_buckets
        and db_adj == gold["adjustments"]
    )

    deliv_path = workspace / "firewall_bucket_plan.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "rollout_id": gold["rollout_id"],
        "waves_completed": gold["waves_completed"],
        "global_capacity_krps": gold["global_capacity_krps"],
        "reserve_krps": gold["reserve_krps"],
        "cluster_count": gold["cluster_count"],
        "adjustments": gold["adjustments"],
        "final_buckets": expected_buckets,
        "converged": True,
        "policy_checksum": expected_checksum,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/fw_bucket/ratelimit.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm01-sec-03-kindness-7', 'M01')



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
