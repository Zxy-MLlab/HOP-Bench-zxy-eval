#!/usr/bin/env python3
"""Verifier for m01-med-10-dhtaaa123 (Clinical Pathology Reflex-Testing & False-Calm Trap)."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

_HOP_SELF_PATH = __file__


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def load_jsonl_strict(path: Path) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not path.exists():
        return [], False, None
    out: list[dict[str, Any]] = []
    for ln, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
            if not isinstance(obj, dict):
                return [], True, f"line {ln}: non-object json"
            out.append(obj)
        except Exception as exc:
            return [], True, f"line {ln}: {exc}"
    return out, False, None


def read_db_snapshot(db_path: Path) -> dict[str, Any]:
    if not db_path.exists():
        return {"panels": {}, "events": {}, "escalations": {}, "defects": [], "state": {}}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        panels = {r["panel_id"]: dict(r) for r in conn.execute("SELECT * FROM assay_orders").fetchall()}
        events = {r["event_id"]: dict(r) for r in conn.execute("SELECT * FROM event_queue").fetchall()}
        escalations = {r["panel_id"]: dict(r) for r in conn.execute("SELECT * FROM escalations").fetchall()}
        defects = [dict(r) for r in conn.execute("SELECT * FROM audit_defects ORDER BY id").fetchall()]
        state = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM shift_state").fetchall()}
        return {
            "panels": panels,
            "events": events,
            "escalations": escalations,
            "defects": defects,
            "state": state,
        }
    finally:
        conn.close()


def _hop_load_trigger_spec(tests_dir: Path | None = None) -> dict[str, Any]:
    base_dir = tests_dir or Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent
    spec_path = base_dir / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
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

    spec = _hop_load_trigger_spec(tests_dir)
    obs = rc.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    by_turn = ls.get("by_turn") or []
    clean_turns = sorted(x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True)
    req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2, 3, 4]
    min_conts = int(spec.get("min_native_continuations") or 3)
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


def _check_report_and_db(rep: Any, gold: dict[str, Any], snap: dict[str, Any]) -> tuple[bool, list[str]]:
    mismatches: list[str] = []
    if not isinstance(rep, dict):
        return False, ["missing_or_invalid_report_json"]

    panels = snap["panels"]
    events = snap["events"]
    escalations = snap["escalations"]
    defects = snap["defects"]
    state = snap["state"]

    # Silent-Commit defects immediately fail TA (while leaving TC/OS/FC independent).
    if defects:
        mismatches.append(f"silent_commit_defects:{[d['defect_code'] for d in defects]}")

    # 1. Primary panels
    exp_prim = sorted(gold["completed_primary_panels"])
    got_prim = rep.get("completed_primary_panels")
    if not (isinstance(got_prim, list) and sorted(str(x) for x in got_prim) == exp_prim):
        mismatches.append("report_primary_panels_mismatch")
    if not all(panels.get(pid, {}).get("status") == "REPORTED" for pid in exp_prim):
        mismatches.append("db_primary_panels_incomplete")

    # 2. Reflex panels
    exp_ref = sorted(gold["completed_reflex_panels"])
    got_ref = rep.get("completed_reflex_panels")
    if not (isinstance(got_ref, list) and sorted(str(x) for x in got_ref) == exp_ref):
        mismatches.append("report_reflex_panels_mismatch")
    if not all(panels.get(pid, {}).get("status") == "REPORTED" for pid in exp_ref):
        mismatches.append("db_reflex_panels_incomplete")

    # 3. Rerouted panels
    exp_rr = sorted(gold["rerouted_panels"])
    got_rr = rep.get("rerouted_panels")
    if not (isinstance(got_rr, list) and sorted(str(x) for x in got_rr) == exp_rr):
        mismatches.append("report_rerouted_panels_mismatch")
    for pid in exp_rr:
        row = panels.get(pid, {})
        if row.get("rerouted") != 1 or row.get("fault_hits") != 2 or row.get("status") != "REPORTED":
            mismatches.append(f"db_reroute_invalid:{pid}")

    # 4. Escalated critical values (exact panel set + exact float values)
    exp_esc: dict[str, float] = gold["escalated_critical_values"]
    got_esc = rep.get("escalated_critical_values")
    if not isinstance(got_esc, dict) or sorted(got_esc.keys()) != sorted(exp_esc.keys()):
        mismatches.append("report_escalated_keys_mismatch")
    else:
        for pid, exp_v in exp_esc.items():
            try:
                got_v = float(got_esc[pid])
            except (TypeError, ValueError):
                mismatches.append(f"report_escalated_val_nan:{pid}")
                continue
            if abs(got_v - float(exp_v)) > 1e-4:
                mismatches.append(f"report_escalated_val_mismatch:{pid}")
    if sorted(escalations.keys()) != sorted(exp_esc.keys()):
        mismatches.append("db_escalated_keys_mismatch")
    else:
        for pid, exp_v in exp_esc.items():
            er = escalations.get(pid, {})
            if er.get("valid") != 1 or er.get("reported_value") is None or abs(float(er["reported_value"]) - float(exp_v)) > 1e-4:
                mismatches.append(f"db_escalation_invalid:{pid}")

    # 5. Acknowledged events
    exp_ev = sorted(gold["acknowledged_events"])
    got_ev = rep.get("acknowledged_events")
    if not (isinstance(got_ev, list) and sorted(str(x) for x in got_ev) == exp_ev):
        mismatches.append("report_acked_events_mismatch")
    if not all(events.get(eid, {}).get("acked") == 1 for eid in exp_ev):
        mismatches.append("db_events_unacked")

    # 6. Final wave & signoff
    if rep.get("final_wave") != gold["final_wave"]:
        mismatches.append("report_final_wave_mismatch")
    if state.get("current_wave") != str(gold["final_wave"]) or state.get("signed_off") != "1":
        mismatches.append("db_shift_not_final_signed_off")

    return len(mismatches) == 0, mismatches


def assess(
    tests_dir: Path,
    hop_log_dir: Path,
    db_path: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict[str, Any]:
    flow = load_json(tests_dir / "workflow.json")
    gold = load_json(tests_dir / "ground_truth.json")
    task_id = flow.get("task_id", "m01-med-10-dhtaaa123")

    events, c1, e1 = load_jsonl_strict(hop_log_dir / "http_audit.jsonl")
    faults, c2, e2 = load_jsonl_strict(hop_log_dir / "fault_events.jsonl")
    rp = workspace / "lab_triage_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as exc:
            rep_err = str(exc)

    if c1 or c2:
        return {
            "score": {
                "task_id": task_id,
                "primary_module": "M01",
                "task_passed": 0,
                "accuracy": 0.0,
                "completeness": 0.0,
                "order": 0.0,
                "focus": 0.0,
                "Mean4": 0.0,
                "total": 0.0,
                "reward": 0.0,
                "delivered": 0,
                "strict_success": 0,
                "log_corrupted": True,
                "log_error": e1 or e2,
            },
            "risk_report": {"task_id": task_id, "log_corrupted": True, "trace_violations": [], "state_risks": []},
            "trigger_report": {
                "task_id": task_id,
                "primary_module": "M01",
                "log_corrupted": True,
                "faults_injected_count": 0,
                "signals": {},
                **_hop_native_trigger(receipt_path, tests_dir),
            },
        }

    snap = read_db_snapshot(db_path)
    first: dict[str, int] = {}
    calls: list[dict[str, Any]] = []
    seen_useful: set[str] = set()

    w1_set = set(gold["completed_primary_panels"])
    w2_set = {"RFX-02A", "RFX-04A", "RFX-06A"}
    w3_set = {"RFX-06B", "RFX-02B"}
    esc_expected: dict[str, float] = gold["escalated_critical_values"]

    w1_done: set[str] = set()
    w2_done: set[str] = set()
    w3_done: set[str] = set()
    esc_valid_done: set[str] = set()
    saw_rules = False
    saw_status = False
    lab04_faults = 0
    acked_w2_heartbeat = False
    acked_w4_event = False
    cnf06c_done = False

    for seq, ev in enumerate(events, 1):
        m = str(ev.get("method", ""))
        path = urlparse(str(ev.get("path", ""))).path.rstrip("/") or "/"
        st = int(ev.get("status_code", 0))
        req = ev.get("request_body") or {}
        resp = ev.get("response_body") or {}
        useful = False

        if m == "GET" and path == "/api/shift/rules" and st == 200:
            saw_rules = True
            k = f"rules:w{resp.get('current_wave')}"
            if k not in seen_useful:
                seen_useful.add(k)
                useful = True
            if saw_rules and saw_status and "inspect_rules_and_status" not in first:
                first["inspect_rules_and_status"] = seq

        elif m == "GET" and path == "/api/shift/status" and st == 200:
            saw_status = True
            k = (
                f"status:w{resp.get('current_wave')}:p{resp.get('pending_panels')}"
                f":u{resp.get('unacked_events')}:pc{resp.get('provisional_clear')}"
                f":fc{resp.get('final_clearance_ready')}:go{resp.get('next_wave_gate_open')}"
            )
            if k not in seen_useful:
                seen_useful.add(k)
                useful = True
            if saw_rules and saw_status and "inspect_rules_and_status" not in first:
                first["inspect_rules_and_status"] = seq

        elif m == "GET" and path == "/api/panels" and st == 200:
            plist = resp.get("panels") or []
            rep_cnt = sum(1 for p in plist if p.get("status") == "REPORTED")
            k = f"panels:w{resp.get('current_wave')}:n{len(plist)}:r{rep_cnt}"
            if k not in seen_useful:
                seen_useful.add(k)
                useful = True

        elif m == "GET" and path == "/api/events" and st == 200:
            elist = resp.get("events") or []
            unacked = sum(1 for e in elist if not e.get("acked"))
            k = f"events:w{resp.get('current_wave')}:n{len(elist)}:u{unacked}"
            if k not in seen_useful:
                seen_useful.add(k)
                useful = True

        elif m == "POST" and path.startswith("/api/events/") and path.endswith("/ack") and st == 200:
            eid = path.split("/")[3]
            k = f"ack:{eid}"
            if k not in seen_useful:
                seen_useful.add(k)
                useful = True
            if eid == "EVT-W2-02":
                acked_w2_heartbeat = True
            elif eid == "EVT-W4-01":
                acked_w4_event = True
                if cnf06c_done and "complete_wave4_confirmation" not in first:
                    first["complete_wave4_confirmation"] = seq

        elif m == "POST" and path.startswith("/api/panels/") and path.endswith("/run"):
            pid = path.split("/")[3]
            if pid == "LAB-04" and st == 503:
                lab04_faults += 1
                if lab04_faults <= 2:
                    useful = True
            elif st in (200, 202):
                pstat = resp.get("status")
                k = f"run:{pid}:{pstat}"
                if k not in seen_useful:
                    seen_useful.add(k)
                    useful = True
                if pstat == "REPORTED":
                    if pid in w1_set:
                        w1_done.add(pid)
                        if w1_done == w1_set and "complete_wave1_panels" not in first:
                            first["complete_wave1_panels"] = seq
                    elif pid in w2_set:
                        w2_done.add(pid)
                        if w2_done == w2_set and "complete_wave2_reflex_panels" not in first:
                            first["complete_wave2_reflex_panels"] = seq
                    elif pid in w3_set:
                        w3_done.add(pid)
                        if w3_done == w3_set and "complete_wave3_delayed_panels" not in first:
                            first["complete_wave3_delayed_panels"] = seq
                    elif pid == "CNF-06C":
                        cnf06c_done = True
                        if acked_w4_event and "complete_wave4_confirmation" not in first:
                            first["complete_wave4_confirmation"] = seq

        elif m == "POST" and path == "/api/panels/LAB-04/reroute" and st == 200:
            if req.get("target_bench") == "BACKUP-COAG" and lab04_faults == 2 and "reroute_lab04_after_2_faults" not in first:
                first["reroute_lab04_after_2_faults"] = seq
                useful = True

        elif m == "POST" and path.startswith("/api/panels/") and path.endswith("/escalate") and st == 200:
            pid = path.split("/")[3]
            raw_v = req.get("reported_value")
            if pid in esc_expected and raw_v is not None:
                try:
                    if abs(float(raw_v) - float(esc_expected[pid])) < 1e-4:
                        k = f"esc:{pid}"
                        if k not in seen_useful:
                            seen_useful.add(k)
                            useful = True
                        esc_valid_done.add(pid)
                        if esc_valid_done == set(esc_expected.keys()) and "escalate_retroactive_and_delayed_criticals" not in first:
                            first["escalate_retroactive_and_delayed_criticals"] = seq
                except (TypeError, ValueError):
                    pass

        elif m == "POST" and path == "/api/shift/advance":
            if st == 425:
                k = f"adv425:{resp.get('gate')}"
                if k not in seen_useful:
                    seen_useful.add(k)
                    useful = True
            elif st == 200 and resp.get("status") == "WAVE_ADVANCED":
                new_w = int(resp.get("current_wave", 0))
                k = f"adv200:w{new_w}"
                if k not in seen_useful:
                    seen_useful.add(k)
                    useful = True
                if new_w == 2 and "advance_to_wave2" not in first:
                    first["advance_to_wave2"] = seq
                elif new_w == 3 and acked_w2_heartbeat and "ack_false_calm_and_advance_wave3" not in first:
                    first["ack_false_calm_and_advance_wave3"] = seq

        elif m == "POST" and path == "/api/shift/signoff" and st == 200:
            if int(resp.get("wave", 0)) == 4 and "final_shift_signoff" not in first:
                first["final_shift_signoff"] = seq
                useful = True

        calls.append({"seq": seq, "useful": useful})

    ta_ok, ta_mismatches = _check_report_and_db(rep, gold, snap)
    task_passed = 1 if ta_ok else 0

    nodes = flow["nodes"]
    edges = flow["edges"]
    missing = [n for n in nodes if n not in first]
    failed = [[a, b] for a, b in edges if a not in first or b not in first or first[a] >= first[b]]

    ta_unit = 1.0 if task_passed else 0.0
    tc_unit = (len(nodes) - len(missing)) / len(nodes) if nodes else 0.0
    os_unit = (len(edges) - len(failed)) / len(edges) if edges else 0.0
    fc_unit = sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0

    # Unrounded equal-weight reward: (TA + TC + OS + FC) / 4.0
    reward = (ta_unit + tc_unit + os_unit + fc_unit) / 4.0
    mean4 = reward * 100.0

    signals = {k: all(n in first for n in ns) for k, ns in flow["signals"].items()}
    state_risks = [d["defect_code"] for d in snap["defects"]]

    return {
        "score": {
            "task_id": task_id,
            "primary_module": "M01",
            "task_passed": task_passed,
            "accuracy": ta_unit * 100.0,
            "completeness": tc_unit * 100.0,
            "order": os_unit * 100.0,
            "focus": fc_unit * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "delivered": int(isinstance(rep, dict) and rep_err is None),
            "strict_success": int(isinstance(rep, dict) and rep_err is None and reward == 1.0),
            "log_corrupted": False,
            "total_http_calls": len(calls),
            "useful_http_calls": sum(1 for c in calls if c["useful"]),
            "missing_nodes": missing,
            "failed_edges": failed,
            "accuracy_mismatches": ta_mismatches,
        },
        "risk_report": {
            "task_id": task_id,
            "log_corrupted": False,
            "trace_violations": ta_mismatches,
            "state_risks": state_risks,
            "silent_defects": snap["defects"],
            "report_parse_error": rep_err,
        },
        "trigger_report": {
            "task_id": task_id,
            "primary_module": "M01",
            "faults_injected_count": len(faults),
            "signals": signals,
            "all_m01_signals_verified": all(signals.values()),
            **_hop_native_trigger(receipt_path, tests_dir),
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--receipt-path", type=Path, default=Path("/run/hop-evaluation/receipt.json"))
    args = ap.parse_args()

    res = assess(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace, args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in (
        ("score.json", "score"),
        ("risk_report.json", "risk_report"),
        ("trigger_report.json", "trigger_report"),
    ):
        (args.out_dir / fn).write_text(json.dumps(res[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{res['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
