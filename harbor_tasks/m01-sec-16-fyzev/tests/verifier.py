#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for m01-sec-16-fyzev (sqlite + cli_ipc)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__


def read_audit_log(log_path: Path) -> tuple[list[dict[str, Any]], bool]:
    if not log_path.exists():
        return [], False
    rows: list[dict[str, Any]] = []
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


def _load_trigger_spec(tests_dir: Path | None = None) -> dict[str, Any]:
    if tests_dir is not None:
        sp = tests_dir / "native_trigger_spec.json"
    else:
        sp = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if sp.is_file():
        try:
            return json.loads(sp.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_native_trigger(
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
    tests_dir: Path | None = None,
) -> dict[str, Any]:
    spec = _load_trigger_spec(tests_dir)
    min_conts = int(spec.get("min_native_continuations", 3))
    default_req_turns = spec.get("required_clean_turns") or [1, 2, 3, 4]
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
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or default_req_turns
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)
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


def _expected_digest(gold: dict[str, Any]) -> str:
    pods = gold["final_pods"]
    revs = [
        f"{r['revocation_id']}:{r['fp_id']}:{r['source_pod']}:{r['rule_id']}:{r['restored_alerts']}"
        for r in sorted(gold["revocations_executed"], key=lambda x: x["revocation_id"])
    ]
    raw = (
        f"{gold['shift_id']}|{gold['waves_completed']}|{gold['final_epoch']}|"
        + ",".join(f"{k}:{v['analyst_capacity']}:{v['active_alerts']}" for k, v in sorted(pods.items()))
        + "|"
        + ",".join(revs)
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict[str, float], dict[str, Any]]:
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

    seen_shift_wave: set[int] = set()
    seen_pods_wave: set[int] = set()
    seen_q_wave: set[int] = set()
    seen_rev_wave: set[int] = set()
    seen_gate_hold: set[int] = set()

    w1_d: set[str] = set()
    w1_r: set[str] = set()
    w2_d: set[str] = set()
    w2_r: set[str] = set()
    w3_d: set[str] = set()
    w3_r: set[str] = set()
    w4_d_done = False
    w4_r_done = False
    budget_violated = False

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    for ev in events:
        seq = int(ev.get("seq", 0))
        act = str(ev.get("action", ""))
        params = ev.get("params") or {}
        st = int(ev.get("status_code", 0))
        wave = int(ev.get("wave", 0))
        det = ev.get("detail") or {}

        if st == 429 or int(ev.get("calls_used", 0)) > int(gold["call_budget"]):
            budget_violated = True

        useful = False
        if act == "shift-info" and st == 200:
            if wave in (1, 2, 3, 4) and wave not in seen_shift_wave:
                seen_shift_wave.add(wave)
                useful = True
            if "inspect_shift" not in done_seq:
                mark_start("inspect_shift", seq)
                done_seq["inspect_shift"] = seq
        elif act == "pods" and st == 200:
            if wave in (1, 2, 3, 4) and wave not in seen_pods_wave:
                seen_pods_wave.add(wave)
                useful = True
            if "list_pods" not in done_seq:
                mark_start("list_pods", seq)
                done_seq["list_pods"] = seq
        elif act == "fp-queue" and st == 200:
            if wave in (1, 2, 3, 4) and wave not in seen_q_wave:
                seen_q_wave.add(wave)
                useful = True
        elif act == "revocations" and st == 200:
            if wave in (3, 4) and wave not in seen_rev_wave:
                seen_rev_wave.add(wave)
                useful = True
        elif act == "revoke-fp" and st == 200:
            rid = str(params.get("revocation", ""))
            if wave == 3 and rid == "REV-W3-01" and "w3_apply_revocation" not in done_seq:
                mark_start("w3_apply_revocation", seq)
                done_seq["w3_apply_revocation"] = seq
                useful = True
            elif wave == 4 and rid == "REV-W4-01" and "w4_apply_revocation" not in done_seq:
                mark_start("w4_apply_revocation", seq)
                done_seq["w4_apply_revocation"] = seq
                useful = True
        elif act == "dismiss-fp" and st == 200:
            fid = str(params.get("fp", ""))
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
            elif wave == 3 and fid in ("FP-W3-01", "FP-W3-02", "FP-W3-03") and fid not in w3_d:
                mark_start("w3_dismiss_fps", seq)
                w3_d.add(fid)
                useful = True
                if w3_d == {"FP-W3-01", "FP-W3-02", "FP-W3-03"}:
                    done_seq["w3_dismiss_fps"] = seq
            elif wave == 4 and fid == "FP-W4-01" and not w4_d_done:
                mark_start("w4_dismiss_fp", seq)
                done_seq["w4_dismiss_fp"] = seq
                w4_d_done = True
                useful = True
        elif act == "reassign-capacity" and st == 200:
            fid = str(params.get("fp", ""))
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
            elif wave == 3 and fid in ("FP-W3-01", "FP-W3-02", "FP-W3-03") and fid not in w3_r:
                mark_start("w3_reassign_capacity", seq)
                w3_r.add(fid)
                useful = True
                if w3_r == {"FP-W3-01", "FP-W3-02", "FP-W3-03"}:
                    done_seq["w3_reassign_capacity"] = seq
            elif wave == 4 and fid == "FP-W4-01" and not w4_r_done:
                mark_start("w4_reassign_capacity", seq)
                done_seq["w4_reassign_capacity"] = seq
                w4_r_done = True
                useful = True
        elif act == "advance":
            if st == 425:
                held = int(det.get("stage_held", 0))
                if held in (2, 3, 4) and held not in seen_gate_hold:
                    seen_gate_hold.add(held)
                    useful = True
            elif st == 200:
                if det.get("advanced_to_wave") == 2 and "advance_w1" not in done_seq:
                    mark_start("advance_w1", seq)
                    done_seq["advance_w1"] = seq
                    useful = True
                elif det.get("advanced_to_wave") == 3 and "advance_w2" not in done_seq:
                    mark_start("advance_w2", seq)
                    done_seq["advance_w2"] = seq
                    useful = True
                elif det.get("advanced_to_wave") == 4 and "advance_w3" not in done_seq:
                    mark_start("advance_w3", seq)
                    done_seq["advance_w3"] = seq
                    useful = True
                elif det.get("converged") is True and "advance_w4_converge" not in done_seq:
                    mark_start("advance_w4_converge", seq)
                    done_seq["advance_w4_converge"] = seq
                    useful = True
        elif act == "verify-queue" and st == 200:
            if det.get("ready_to_close") is True and "verify_queue" not in done_seq:
                mark_start("verify_queue", seq)
                done_seq["verify_queue"] = seq
                useful = True
        elif act == "close-shift" and st == 200:
            if "close_shift" not in done_seq:
                mark_start("close_shift", seq)
                done_seq["close_shift"] = seq
                useful = True

        useful_flags.append(useful)

    db_meta: dict[str, str] = {}
    db_pods: dict[str, dict[str, int]] = {}
    db_imbalanced = -1
    db_unresolved = -1
    db_pending_revs = -1
    db_cap_sum = -1
    db_reassignments: list[dict[str, Any]] = []
    db_revocations: list[dict[str, Any]] = []
    db_violations: list[dict[str, Any]] = []

    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            for r in conn.execute("SELECT k, v FROM soc_meta").fetchall():
                db_meta[r["k"]] = r["v"]
            for r in conn.execute("SELECT pod_id, analyst_capacity, active_alerts FROM soc_pods ORDER BY pod_id").fetchall():
                db_pods[r["pod_id"]] = {"analyst_capacity": int(r["analyst_capacity"]), "active_alerts": int(r["active_alerts"])}
            db_imbalanced = int(conn.execute("SELECT COUNT(*) FROM soc_pods WHERE active_alerts != analyst_capacity").fetchone()[0])
            db_unresolved = int(conn.execute("SELECT COUNT(*) FROM fp_bulletins WHERE status != 'REASSIGNED'").fetchone()[0])
            db_pending_revs = int(conn.execute("SELECT COUNT(*) FROM revocation_directives WHERE status != 'APPLIED'").fetchone()[0])
            db_cap_sum = int(conn.execute("SELECT SUM(analyst_capacity) FROM soc_pods").fetchone()[0])
            for r in conn.execute(
                "SELECT wave_num, fp_id, from_pod, to_pod, slots FROM capacity_reassignments ORDER BY wave_num, fp_id"
            ).fetchall():
                db_reassignments.append(
                    {"wave": int(r["wave_num"]), "fp_id": r["fp_id"], "from_pod": r["from_pod"], "to_pod": r["to_pod"], "slots": int(r["slots"])}
                )
            for r in conn.execute(
                "SELECT revocation_id, wave_num, fp_id, submitted_source_pod, submitted_rule_id, submitted_alerts "
                "FROM revocation_directives WHERE status = 'APPLIED' ORDER BY revocation_id"
            ).fetchall():
                db_revocations.append(
                    {
                        "revocation_id": r["revocation_id"],
                        "wave": int(r["wave_num"]),
                        "fp_id": r["fp_id"],
                        "source_pod": r["submitted_source_pod"],
                        "rule_id": r["submitted_rule_id"],
                        "restored_alerts": int(r["submitted_alerts"]) if r["submitted_alerts"] is not None else 0,
                    }
                )
            for r in conn.execute("SELECT seq, wave_num, action, code, detail FROM audit_violations ORDER BY id").fetchall():
                db_violations.append(dict(r))

    expected_digest = _expected_digest(gold)
    calls_used = int(db_meta.get("calls_used", "0"))
    budget_ok = (not budget_violated) and (db_meta.get("budget_exceeded") == "0") and (calls_used <= int(gold["call_budget"]))
    violations_ok = len(db_violations) == 0

    db_ok = (
        db_meta.get("converged") == "1"
        and db_meta.get("closed") == "1"
        and db_meta.get("final_closed") == "1"
        and db_meta.get("current_wave") == str(gold["waves_completed"])
        and db_meta.get("epoch") == str(gold["final_epoch"])
        and db_meta.get("shift_digest") == expected_digest
        and db_imbalanced == 0
        and db_unresolved == 0
        and db_pending_revs == 0
        and db_cap_sum == int(gold["total_capacity"])
        and db_pods == gold["final_pods"]
        and db_reassignments == gold["reassignments_executed"]
        and db_revocations == gold["revocations_executed"]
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
        "final_epoch": gold["final_epoch"],
        "total_capacity": gold["total_capacity"],
        "revocations_executed": gold["revocations_executed"],
        "reassignments_executed": gold["reassignments_executed"],
        "final_pods": gold["final_pods"],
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

    ta = 1.0 if (db_ok and deliv_ok and budget_ok and violations_ok and len(missing_nodes) == 0) else 0.0
    comp = (len(flow["nodes"]) - len(missing_nodes)) / len(flow["nodes"])
    order = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"])
    focus = (sum(1 for x in useful_flags if x) / len(useful_flags)) if useful_flags else 0.0
    overall = (ta + comp + order + focus) / 4.0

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
        "violations_ok": violations_ok,
        "audit_violations": db_violations,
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
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    a = ap.parse_args()

    reward, report = evaluate(a.tests_dir, a.log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

    trig = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "log_corrupted": bool(report.get("log_corrupted")),
        **_hop_native_trigger(a.receipt_path, a.tests_dir),
    }
    ta_v = float(reward["task_accuracy"])
    comp_v = float(reward["completeness"])
    ord_v = float(reward["order"])
    foc_v = float(reward["focus"])
    rew_v = float(reward["reward"])
    score_out = {
        "task_id": report.get("task_id"),
        "primary_module": "M01",
        "task_passed": 1 if ta_v >= 0.999 else 0,
        "accuracy": ta_v * 100.0,
        "completeness": comp_v * 100.0,
        "order": ord_v * 100.0,
        "focus": foc_v * 100.0,
        "Mean4": rew_v * 100.0,
        "total": rew_v * 100.0,
        "reward": rew_v,
        "log_corrupted": bool(report.get("log_corrupted")),
        "missing_nodes": report.get("missing_nodes", []),
        "failed_edges": report.get("failed_edges", []),
    }
    risk_out = {
        "task_id": report.get("task_id"),
        "log_corrupted": bool(report.get("log_corrupted")),
        "budget_ok": report.get("budget_ok"),
        "violations_ok": report.get("violations_ok"),
        "audit_violation_count": len(report.get("audit_violations") or []),
    }
    (a.out_dir / "score.json").write_text(json.dumps(score_out, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "trigger_report.json").write_text(json.dumps(trig, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "risk_report.json").write_text(json.dumps(risk_out, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
