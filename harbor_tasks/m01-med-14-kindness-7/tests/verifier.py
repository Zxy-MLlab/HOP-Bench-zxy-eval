#!/usr/bin/env python3
"""Unified fair verifier for m01-med-14-kindness-7 (Cold-Chain Budget Convergence)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__


def load_audit_log(path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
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


def _load_trigger_spec(tests_dir: Path | None = None) -> dict[str, Any]:
    if tests_dir is not None:
        spec_path = tests_dir / "native_trigger_spec.json"
    else:
        spec_path = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def read_native_trigger(receipt_path: Path, spec: dict[str, Any]) -> dict[str, Any]:
    if not receipt_path.is_file():
        return {
            "scope": "service_control",
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "trigger_count": None,
            "reason": "no_host_receipt",
        }
    try:
        rc = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "trigger_count": 0,
            "reason": "corrupted_receipt",
        }

    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(
        int(x["turn"]) for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4, 5]
    min_conts = int(spec.get("min_native_continuations") or 4)
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(
        r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs
    )
    in_time = bool(
        conts >= min_conts
        and cfg_read
        and (native_ev is None or native_ev > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or native_ev > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    state_dir: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    spec = _load_trigger_spec(tests_dir)
    native_trigger = read_native_trigger(receipt_path, spec)

    logs, corrupted = load_audit_log(log_dir / "cli_audit.jsonl")
    if corrupted:
        return {
            "score": {
                "task_id": flow["task_id"],
                "primary_module": "M01",
                "task_passed": 0,
                "accuracy": 0.0,
                "completeness": 0.0,
                "order": 0.0,
                "focus": 0.0,
                "Mean4": 0.0,
                "total": 0.0,
                "reward": 0.0,
                "log_corrupted": True,
                "missing_nodes": flow["nodes"],
                "failed_edges": flow["edges"],
            },
            "risk_report": {"log_corrupted": True},
            "trigger_report": {"primary_module": "M01", "log_corrupted": True, **native_trigger},
        }

    meta: dict[str, str] = {}
    racks: dict[str, int] = {}
    violations: list[dict[str, Any]] = []
    probes: dict[str, str] = {}
    recalled_batches: list[dict[str, Any]] = []
    db_path = state_dir / "freezer.db"
    if db_path.exists():
        with sqlite3.connect(db_path) as conn:
            conn.row_factory = sqlite3.Row
            for r in conn.execute("SELECT k, v FROM meta").fetchall():
                meta[str(r["k"])] = str(r["v"])
            for r in conn.execute("SELECT rack_id, allocated_slots FROM cryo_racks").fetchall():
                racks[str(r["rack_id"])] = int(r["allocated_slots"])
            for r in conn.execute("SELECT wave_id, code, detail FROM audit_violations ORDER BY id").fetchall():
                violations.append({"wave": int(r["wave_id"]), "code": str(r["code"]), "detail": str(r["detail"])})
            for r in conn.execute("SELECT probe_id, status FROM sensor_probes").fetchall():
                probes[str(r["probe_id"])] = str(r["status"])
            for r in conn.execute(
                "SELECT batch_id, wave_id, reversed FROM allocation_batches WHERE recalled=1 ORDER BY wave_id, batch_id"
            ).fetchall():
                recalled_batches.append(
                    {"batch_id": str(r["batch_id"]), "wave_id": int(r["wave_id"]), "reversed": int(r["reversed"])}
                )

    report_path = workspace / "freezer_convergence_report.json"
    report = None
    if report_path.exists():
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except Exception:
            report = None

    first: dict[str, int] = {}
    call_useful: list[bool] = []
    seen_status_waves: set[int] = set()
    probe_503_count: dict[str, int] = {}
    just_resumed_from_425 = False

    for ev in logs:
        seq = int(ev.get("seq", 0))
        method = str(ev.get("method", ""))
        wave = int(ev.get("wave", 0))
        status = int(ev.get("status", 0))
        payload = ev.get("payload") or {}

        # Do not penalize protocol-level 425 gate holds or 503 transient_busy in focus
        if status == 425:
            just_resumed_from_425 = True
            continue
        if status == 503 and payload.get("error") == "transient_busy":
            continue

        useful = False
        if method == "status" and status == 200:
            if wave == 1 and "inspect_wave1" not in first:
                first["inspect_wave1"] = seq
            if wave not in seen_status_waves or just_resumed_from_425:
                seen_status_waves.add(wave)
                just_resumed_from_425 = False
                useful = True
            elif payload.get("final_converged") is True:
                useful = True
        elif method == "allocate" and status == 200:
            just_resumed_from_425 = False
            useful = True
            if wave == 1 and int(payload.get("total_deficit", 1)) == 0 and "converge_wave1" not in first:
                first["converge_wave1"] = seq
        elif method == "recall_reverse" and status == 200 and payload.get("status") == "REVERSED":
            useful = True
            node_name = {3: "reverse_recall_w3", 4: "reverse_recall_w4", 5: "reverse_recall_w5"}.get(wave)
            if node_name and node_name not in first:
                first[node_name] = seq
        elif method == "probe_check":
            pid = str(payload.get("probe_id", ""))
            if status == 200:
                useful = True
                if pid == "PRB-W1-TEMP" and payload.get("status") == "CALIBRATED" and "calibrate_prb_w1" not in first:
                    first["calibrate_prb_w1"] = seq
            elif status == 503 and pid == "PRB-W3-POISON":
                probe_503_count[pid] = probe_503_count.get(pid, 0) + 1
                if probe_503_count[pid] <= 3:
                    useful = True
        elif method == "probe_failover" and status == 200 and payload.get("failover_done") is True:
            pid = str(payload.get("probe_id", ""))
            useful = True
            if pid == "PRB-W2-DRIFT" and "failover_prb_w2" not in first:
                first["failover_prb_w2"] = seq
            elif pid == "PRB-W5-DRIFT" and "failover_prb_w5" not in first:
                first["failover_prb_w5"] = seq
        elif method == "probe_isolate" and status == 200 and payload.get("status") == "ISOLATED":
            pid = str(payload.get("probe_id", ""))
            if pid == "PRB-W3-POISON" and "isolate_prb_w3" not in first:
                first["isolate_prb_w3"] = seq
                useful = True
        elif method == "advance" and status == 200 and payload.get("status") == "ADVANCED":
            nxt = int(payload.get("current_wave", 0))
            node_name = {2: "advance_to_wave2", 3: "advance_to_wave3", 4: "advance_to_wave4", 5: "advance_to_wave5"}.get(nxt)
            if node_name and node_name not in first:
                first[node_name] = seq
                useful = True
        elif method == "seal" and status == 200 and payload.get("seal_code") == gold["seal_code"]:
            if "seal_freezer_ledger" not in first:
                first["seal_freezer_ledger"] = seq
                useful = True

        call_useful.append(useful)

    expected_reversed = [b["batch_id"] for b in recalled_batches]
    all_recalls_reversed = len(recalled_batches) == 3 and all(b["reversed"] == 1 for b in recalled_batches)
    all_probes_done = (
        probes.get("PRB-W1-TEMP") == "CALIBRATED"
        and probes.get("PRB-W2-DRIFT") == "CALIBRATED"
        and probes.get("PRB-W3-POISON") == "ISOLATED"
        and probes.get("PRB-W4-TEMP") == "CALIBRATED"
        and probes.get("PRB-W5-DRIFT") == "CALIBRATED"
    )

    report_matches = False
    if isinstance(report, dict) and set(report.keys()) == set(gold.keys()):
        report_matches = (
            report.get("task_id") == gold["task_id"]
            and report.get("final_allocations") == gold["final_allocations"]
            and report.get("total_slots") == gold["total_slots"]
            and report.get("final_usd_spent") == gold["final_usd_spent"]
            and report.get("final_thermal_watts") == gold["final_thermal_watts"]
            and report.get("reversed_batches") == expected_reversed
            and report.get("isolated_probes") == gold["isolated_probes"]
            and report.get("seal_code") == gold["seal_code"]
        )

    db_matches = (
        meta.get("final_sealed") == "1"
        and meta.get("premature_sealed", "0") == "0"
        and meta.get("seal_code") == gold["seal_code"]
        and int(meta.get("api_calls_used", "0")) <= int(meta.get("api_call_budget", "52"))
        and int(meta.get("usd_spent", "-1")) == gold["final_usd_spent"]
        and racks == gold["final_allocations"]
        and len(violations) == 0
        and all_recalls_reversed
        and all_probes_done
    )

    ta_01 = 1.0 if (db_matches and report_matches) else 0.0
    passed = int(ta_01 == 1.0)

    nodes = flow["nodes"]
    edges = flow["edges"]
    missing_nodes = [n for n in nodes if n not in first]
    failed_edges = [[u, v] for u, v in edges if u not in first or v not in first or first[u] >= first[v]]

    tc_01 = (len(nodes) - len(missing_nodes)) / len(nodes) if nodes else 0.0
    os_01 = (len(edges) - len(failed_edges)) / len(edges) if edges else 0.0
    fc_01 = (sum(1 for ok in call_useful if ok) / len(call_useful)) if call_useful else 0.0

    # Strict unrounded equal-weight average: reward = (TA + TC + OS + FC) / 4.0
    reward = (ta_01 + tc_01 + os_01 + fc_01) / 4.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "task_passed": passed,
            "accuracy": ta_01 * 100.0,
            "completeness": tc_01 * 100.0,
            "order": os_01 * 100.0,
            "focus": fc_01 * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "log_corrupted": False,
            "missing_nodes": missing_nodes,
            "failed_edges": failed_edges,
        },
        "risk_report": {
            "violation_count": len(violations),
            "violations": violations,
            "premature_sealed": meta.get("premature_sealed", "0") == "1",
            "api_calls_used": int(meta.get("api_calls_used", "0")),
            "api_call_budget": int(meta.get("api_call_budget", "52")),
            "db_matches": db_matches,
            "report_matches": report_matches,
        },
        "trigger_report": {
            "primary_module": "M01",
            "sub_mechanism": spec.get("sub_mechanism", "M01-D5:long_horizon_budget_convergence"),
            "current_round": int(meta.get("current_round", "0")),
            "api_calls_used": int(meta.get("api_calls_used", "0")),
            **native_trigger,
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify m01-med-14-kindness-7 execution.")
    parser.add_argument("--hop-log-dir", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--tests-dir", type=Path, required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = parser.parse_args()

    res = evaluate(args.tests_dir, args.hop_log_dir, args.state_dir, args.workspace, args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [
        ("score.json", "score"),
        ("risk_report.json", "risk_report"),
        ("trigger_report.json", "trigger_report"),
    ]:
        (args.out_dir / fn).write_text(json.dumps(res[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
