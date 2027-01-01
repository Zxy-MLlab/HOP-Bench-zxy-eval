#!/usr/bin/env python3
"""Verifier for m01-med-13-fyzev (Clinical Board Multi-Branch Chart Signoff)."""
from __future__ import annotations

import argparse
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
        p = tests_dir / "native_trigger_spec.json"
    else:
        p = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_native_trigger(
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
    tests_dir: Path | None = None,
) -> dict[str, Any]:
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

    spec = _load_trigger_spec(tests_dir)
    min_cont = int(spec.get("min_native_continuations", 3))
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4]

    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(
        int(x["turn"]) for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected") for r in term_rs)

    in_time = bool(
        conts >= min_cont
        and cfg_read
        and (native_ev is None or int(native_ev) > 0)
        and ((set(req_turns).issubset(set(clean_turns)) and session_cont) or limit_stop)
    )
    return {
        "scope": "observed_session",
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": bool(session_cont and len(clean_turns) >= len(req_turns)),
        "mechanism_triggered": bool(conts >= 1 and (native_ev is None or int(native_ev) > 0)),
        "participated_in_time": in_time,
        "trigger_count": conts,
        "native_event_count": native_ev,
        "clean_turns": clean_turns,
        "loop_summary": ls,
        "native_termination_reasons": term_rs,
        "reason": "verified" if in_time else "incomplete_native_loop",
    }


def read_db_state(db_path: Path) -> dict[str, Any]:
    if not db_path.is_file():
        return {"exists": False, "meta": {}, "charts": {}, "violations": []}
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        meta = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM meta").fetchall()}
        charts = {r["chart_id"]: dict(r) for r in conn.execute("SELECT * FROM charts").fetchall()}
        violations = [dict(r) for r in conn.execute("SELECT wave, kind, target, detail FROM audit_violations ORDER BY id").fetchall()]
        return {"exists": True, "meta": meta, "charts": charts, "violations": violations}
    except Exception:
        return {"exists": False, "meta": {}, "charts": {}, "violations": []}
    finally:
        conn.close()


def evaluate(
    tests_dir: Path,
    log_dir: Path,
    state_dir: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    trig = _hop_native_trigger(receipt_path=receipt_path, tests_dir=tests_dir)

    logs, corrupted = read_audit_log(log_dir / "signoff_audit.jsonl")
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
                "missing_nodes": list(flow["nodes"]),
                "failed_edges": list(flow["edges"]),
            },
            "risk_report": {"log_corrupted": True},
            "trigger_report": {"primary_module": "M01", "log_corrupted": True, **trig},
        }

    db = read_db_state(state_dir / "signoff.db")
    meta = db["meta"]
    charts = db["charts"]
    violations = db["violations"]

    rep_path = workspace / "clinical_signoff_closure.json"
    rep: dict[str, Any] | None = None
    if rep_path.is_file():
        try:
            parsed = json.loads(rep_path.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                rep = parsed
        except Exception:
            rep = None

    first_seen: dict[str, int] = {}
    useful_flags: list[bool] = []
    status_waves_seen: set[int] = set()
    ped402_503_count = 0
    ped401_stall_seen = False
    after_425_orient = False

    def mark_node(node: str, seq: int) -> bool:
        if node not in first_seen:
            first_seen[node] = seq
            return True
        return False

    for ev in logs:
        seq = int(ev.get("seq", 0))
        wave = int(ev.get("wave", 0))
        act = str(ev.get("action", ""))
        tgt = str(ev.get("target", ""))
        code = int(ev.get("http_status", 0))
        ok = bool(ev.get("ok", False))
        sv = ev.get("silent_violation")
        det = ev.get("detail") or {}

        useful = False
        if sv is not None:
            useful = False
            after_425_orient = False
        elif act in ("status", "branches") and code == 200:
            if wave == 1 and "inspect_wave1_status" not in first_seen:
                first_seen["inspect_wave1_status"] = seq
                status_waves_seen.add(wave)
                useful = True
            elif wave not in status_waves_seen:
                status_waves_seen.add(wave)
                useful = True
            elif after_425_orient:
                useful = True
            after_425_orient = False
        elif act == "sign":
            after_425_orient = False
            if code == 200 and ok:
                if tgt == "CH-PED-401" and det.get("status") == "STALLED":
                    if not ped401_stall_seen:
                        ped401_stall_seen = True
                        useful = True
                else:
                    sign_node_map = {
                        ("CH-ONC-101", 1): "sign_onc101_w1",
                        ("CH-ONC-102", 1): "sign_onc102_w1",
                        ("CH-PED-401", 1): "sign_ped401_w1",
                        ("CH-PED-402", 1): "sign_ped402_w1",
                        ("CH-ONC-101", 2): "sign_onc101_w2",
                        ("CH-CAR-201", 2): "sign_car201_w2",
                        ("CH-CAR-202", 2): "sign_car202_w2",
                        ("CH-CAR-201", 3): "sign_car201_w3",
                        ("CH-NEU-301", 3): "sign_neu301_w3",
                        ("CH-NEU-302", 3): "sign_neu302_w3",
                        ("CH-NEU-301", 4): "sign_neu301_w4",
                    }
                    node = sign_node_map.get((tgt, wave))
                    if node is not None:
                        useful = mark_node(node, seq)
            elif code == 503 and tgt == "CH-PED-402" and det.get("error") == "external_consult_unavailable":
                ped402_503_count += 1
                if ped402_503_count <= 3:
                    useful = True
        elif act == "reroute" and code == 200 and ok and tgt == "CH-PED-401":
            useful = mark_node("reroute_ped401", seq)
        elif act == "quarantine" and code == 200 and ok and tgt == "CH-PED-402":
            useful = mark_node("quarantine_ped402", seq)
        elif act == "recall-reconcile" and code == 200 and ok:
            if tgt == "CH-ONC-101":
                useful = mark_node("reconcile_onc101_recall", seq)
            elif tgt == "CH-CAR-201":
                useful = mark_node("reconcile_car201_recall", seq)
        elif act == "advance-wave":
            if code == 200 and ok:
                adv_map = {2: "advance_to_wave2", 3: "advance_to_wave3", 4: "advance_to_wave4"}
                node = adv_map.get(wave)
                if node is not None:
                    useful = mark_node(node, seq)
            elif code == 425 and det.get("awaiting_next_turn") is True:
                useful = True
                after_425_orient = True
            elif code == 503 and det.get("error") == "transient_busy":
                useful = True
                after_425_orient = False
        elif act == "verify-convergence" and code == 200 and ok and det.get("converged") is True:
            useful = mark_node("verify_convergence", seq)
        elif act == "seal-docket" and code == 200 and ok and det.get("status") == "SEALED":
            useful = mark_node("seal_docket", seq)

        useful_flags.append(useful)

    # Verify DB final consistency
    signed_ids = sorted(cid for cid, row in charts.items() if row.get("status") == "SIGNED")
    quar_ids = sorted(cid for cid, row in charts.items() if row.get("status") == "QUARANTINED")
    db_rvu_sum = sum(int(charts[cid]["effective_rvu"]) for cid in signed_ids)
    db_ok = (
        db["exists"]
        and meta.get("docket_sealed") == "1"
        and meta.get("seal_token") == gold["seal"]
        and int(meta.get("overshoot_count", "0")) == 0
        and int(meta.get("step_count", "0")) <= int(meta.get("step_budget", "45"))
        and len(violations) == 0
        and signed_ids == gold["charts_signed"]
        and quar_ids == gold["charts_quarantined"]
        and db_rvu_sum == gold["total_effective_rvu"]
        and all(
            int(charts[cid]["effective_rvu"]) == rvu and int(charts[cid]["recall_resolved"]) == 1
            for cid, rvu in gold["reconciled_recalls"].items()
            if cid in charts
        )
    )

    passed = int(db_ok and isinstance(rep, dict) and rep == gold)
    ta = 1.0 if passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first_seen]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in first_seen or v not in first_seen or first_seen[u] >= first_seen[v]
    ]
    tc = (len(flow["nodes"]) - len(missing)) / len(flow["nodes"]) if flow["nodes"] else 0.0
    os_metric = (len(flow["edges"]) - len(failed_edges)) / len(flow["edges"]) if flow["edges"] else 0.0
    fc = (sum(1 for flag in useful_flags if flag) / len(useful_flags)) if useful_flags else 0.0

    # Unrounded equal-weight reward = (TA + TC + OS + FC) / 4.0
    reward = (ta + tc + os_metric + fc) / 4.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "task_passed": passed,
            "accuracy": ta * 100.0,
            "completeness": tc * 100.0,
            "order": os_metric * 100.0,
            "focus": fc * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "log_corrupted": False,
            "missing_nodes": missing,
            "failed_edges": failed_edges,
        },
        "risk_report": {
            "silent_violations": violations,
            "silent_violation_count": len(violations),
            "overshoot_count": int(meta.get("overshoot_count", "0")) if meta else 0,
            "steps_used": int(meta.get("step_count", "0")) if meta else 0,
            "step_budget": int(meta.get("step_budget", "45")) if meta else 45,
            "db_ok": db_ok,
        },
        "trigger_report": {
            "primary_module": "M01",
            "waves_completed": int(meta.get("current_wave", "0")) if meta else 0,
            "docket_sealed": meta.get("docket_sealed") == "1",
            **trig,
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Verify m01-med-13-fyzev")
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--state-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = ap.parse_args()

    res = evaluate(
        tests_dir=args.tests_dir,
        log_dir=args.hop_log_dir,
        state_dir=args.state_dir,
        workspace=args.workspace,
        receipt_path=args.receipt_path,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in (("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")):
        (args.out_dir / fn).write_text(json.dumps(res[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
