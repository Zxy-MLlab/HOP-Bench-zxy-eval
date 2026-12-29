#!/usr/bin/env python3
"""Verifier for m01-fin-13-dhtaaa123 (Insurance Catastrophe Reinsurance Layer Settlement Loop)."""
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
    events, corrupted = read_audit_log(log_dir / "cat_reins_audit.jsonl")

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
    seen_adj_wave: set[int] = set()
    w1_cb_seen: set[str] = set()
    w1_tu_seen: set[str] = set()
    w2_cb_seen: set[str] = set()
    w2_tu_seen: set[str] = set()
    w3_cb_done = False
    w3_tu_done = False
    chk_seen = False
    budget_violated_in_log = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = str(ev.get("method", ""))
        path = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        wave = int(ev.get("wave", 0))
        resp = ev.get("resp") or {}
        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated_in_log = True

        parts = [p for p in path.split("/") if p]
        useful = False
        if m == "GET" and path == "/api/v1/program" and st == 200:
            if "load_program" not in done_seq:
                mark_start("load_program", seq)
                done_seq["load_program"] = seq
                useful = True
        elif m == "GET" and path == "/api/v1/treaties" and st == 200:
            if "load_treaties" not in done_seq:
                mark_start("load_treaties", seq)
                done_seq["load_treaties"] = seq
                useful = True
        elif m == "GET" and path == "/api/v1/adjustments" and st == 200:
            if wave in (1, 2, 3) and wave not in seen_adj_wave:
                seen_adj_wave.add(wave)
                useful = True
        elif m == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "treaties"] and parts[4] == "clawback" and st == 200:
            tid = parts[3]
            if wave == 1 and tid in ("TRT-A1", "TRT-B2") and tid not in w1_cb_seen:
                mark_start("w1_clawbacks", seq)
                w1_cb_seen.add(tid)
                useful = True
                if w1_cb_seen == {"TRT-A1", "TRT-B2"}:
                    done_seq["w1_clawbacks"] = seq
            elif wave == 2 and tid in ("TRT-C1", "TRT-D2") and tid not in w2_cb_seen:
                mark_start("w2_clawbacks", seq)
                w2_cb_seen.add(tid)
                useful = True
                if w2_cb_seen == {"TRT-C1", "TRT-D2"}:
                    done_seq["w2_clawbacks"] = seq
            elif wave == 3 and tid == "TRT-B1" and not w3_cb_done:
                mark_start("w3_settle_and_converge", seq)
                w3_cb_done = True
                useful = True
        elif m == "POST" and len(parts) == 5 and parts[:3] == ["api", "v1", "treaties"] and parts[4] == "topup" and st == 200:
            tid = parts[3]
            if wave == 1 and tid not in w1_tu_seen:
                mark_start("w1_topups", seq)
                w1_tu_seen.add(tid)
                useful = True
                if resp.get("residual_gap_usd") == 0 and "w1_topups" not in done_seq:
                    done_seq["w1_topups"] = seq
            elif wave == 2 and tid not in w2_tu_seen:
                mark_start("w2_topups", seq)
                w2_tu_seen.add(tid)
                useful = True
                if resp.get("residual_gap_usd") == 0 and "w2_topups" not in done_seq:
                    done_seq["w2_topups"] = seq
            elif wave == 3 and not w3_tu_done:
                mark_start("w3_settle_and_converge", seq)
                w3_tu_done = True
                useful = True
        elif m == "POST" and path == "/api/v1/waves/advance" and st == 200:
            if resp.get("advanced_to_wave") == 2 and "advance_w1" not in done_seq:
                mark_start("advance_w1", seq)
                done_seq["advance_w1"] = seq
                useful = True
            elif resp.get("advanced_to_wave") == 3 and "advance_w2" not in done_seq:
                mark_start("advance_w2", seq)
                done_seq["advance_w2"] = seq
                useful = True
            elif resp.get("converged") is True and "w3_settle_and_converge" not in done_seq:
                mark_start("w3_settle_and_converge", seq)
                done_seq["w3_settle_and_converge"] = seq
                useful = True
        elif m == "GET" and path == "/api/v1/convergence/check" and st == 200:
            if not chk_seen and resp.get("ready_to_close") is True:
                chk_seen = True
                useful = True
        elif m == "POST" and path == "/api/v1/settlement/close" and st == 200:
            if "close_settlement" not in done_seq:
                mark_start("close_settlement", seq)
                done_seq["close_settlement"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_treaties: dict[str, int] = {}
    db_cb: list[dict] = []
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM program_meta").fetchall():
                db_meta[k] = v
            for tid, ceded in c.execute("SELECT treaty_id, ceded_usd FROM treaties ORDER BY treaty_id").fetchall():
                db_treaties[tid] = int(ceded)
            for wv, tid, amt in c.execute(
                "SELECT wave_num, treaty_id, clawback_usd FROM wave_clawbacks WHERE status='APPLIED' ORDER BY wave_num, treaty_id"
            ).fetchall():
                db_cb.append({"wave": int(wv), "treaty_id": tid, "clawback_usd": int(amt)})

    expected_map = gold["treaty_final_ceded_usd"]
    payload = f"{gold['event_id']}|{gold['waves_settled']}|{gold['final_ceded_usd']}|{','.join(f'{k}:{v}' for k, v in sorted(expected_map.items()))}"
    expected_digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated_in_log) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("closed") == "1"
        and db_meta.get("current_wave") == "3"
        and db_meta.get("settlement_digest") == expected_digest
        and db_treaties == expected_map
        and db_cb == gold["applied_clawbacks"]
        and sum(db_treaties.values()) == int(gold["final_ceded_usd"])
    )

    deliv_path = workspace / "cat_reins_settlement.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "event_id": gold["event_id"],
        "waves_settled": gold["waves_settled"],
        "target_ceded_usd": gold["target_ceded_usd"],
        "final_ceded_usd": gold["final_ceded_usd"],
        "applied_clawbacks": gold["applied_clawbacks"],
        "treaty_final_ceded_usd": expected_map,
        "converged": True,
        "settlement_digest": expected_digest,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/cat_reins/reinsurance.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(a.out_dir), 'm01-fin-13-dhtaaa123', 'M01')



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
