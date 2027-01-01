#!/usr/bin/env python3
"""Equal-weight 4-axis binary-TA verifier for 6-stage m01-fin-17-kindness-7."""

from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__


def load_jsonl(path: Path) -> tuple[list[dict], bool]:
    if not path.exists():
        return [], False
    rows: list[dict] = []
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


def _load_trigger_spec(tests_dir: Path | None = None) -> dict:
    base = tests_dir or Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent
    spec_path = base / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return json.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _native_trigger(receipt_path: Path = Path("/run/hop-evaluation/receipt.json"), tests_dir: Path | None = None) -> dict:
    spec = _load_trigger_spec(tests_dir)
    min_conts = int(spec.get("min_native_continuations", 5))
    req_turns_default = spec.get("required_clean_turns") or [1, 2, 3, 4, 5, 6]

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
    req_turns = rc.get("required_turns") or req_turns_default
    session_cont = bool(rc.get("session_continued"))
    cfg_read = bool(rc.get("config_read"))
    native_ev = rc.get("native_event_count")
    term_rs = [t.get("native_termination_reason") for t in (rc.get("turns") or []) if isinstance(t, dict)]
    limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT") for r in term_rs)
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
        "trigger_condition_met": bool(session_cont and set(req_turns).issubset(set(clean_turns))),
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
    hop_log_dir: Path,
    db_path: Path,
    workspace: Path,
    receipt_path: Path = Path("/run/hop-evaluation/receipt.json"),
) -> dict:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad_logs = load_jsonl(hop_log_dir / "wire_audit.jsonl")
    faults, bad_faults = load_jsonl(hop_log_dir / "fault_events.jsonl")

    if bad_logs or bad_faults:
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
            "trigger_report": {"task_id": flow["task_id"], "primary_module": "M01", "log_corrupted": True, **_native_trigger(receipt_path, tests_dir)},
        }

    wires, cases, meta, snaps, reconciles, tx_rows, violations, events = {}, {}, {}, {}, {}, {}, [], {}
    if db_path.exists():
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            wires = {r["wire_id"]: dict(r) for r in conn.execute("SELECT * FROM wires").fetchall()}
            cases = {r["case_id"]: dict(r) for r in conn.execute("SELECT * FROM aml_cases").fetchall()}
            meta = {r["k"]: r["v"] for r in conn.execute("SELECT k, v FROM desk_meta").fetchall()}
            snaps = {str(r["stage"]): dict(r) for r in conn.execute("SELECT * FROM stage_snapshots").fetchall()}
            reconciles = {str(r["stage"]): dict(r) for r in conn.execute("SELECT * FROM budget_reconciliations").fetchall()}
            tx_rows = {r["tx_id"]: dict(r) for r in conn.execute("SELECT * FROM tx_receipts").fetchall()}
            violations = [dict(r) for r in conn.execute("SELECT * FROM audit_violations").fetchall()]
            events = {r["event_id"]: dict(r) for r in conn.execute("SELECT * FROM event_queue").fetchall()}

    rp = workspace / "wire_investigation_report.json"
    rep = None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception:
            rep = None

    first: dict[str, int] = {}
    useful_flags: list[bool] = []
    seen: set[str] = set()
    cleared_set: set[str] = set()
    held_set: set[str] = set()
    poll_counts = {"AML-W04": 0, "AML-W07": 0, "AML-W09": 0, "AML-W11": 0, "AML-W13": 0}
    poll_limits = {"AML-W04": 1, "AML-W07": 1, "AML-W09": 3, "AML-W11": 4, "AML-W13": 2}
    s3_rev: set[str] = set()
    s4_rev: set[str] = set()
    s6_rev: set[str] = set()
    s5_acked: set[str] = set()
    cur_stage = 1

    for row in logs:
        seq = int(row["seq"])
        path = str(row["path"])
        query = row.get("query") or {}
        body = row.get("body") or {}
        status = int(row["status"])
        resp = row.get("resp") or {}
        ok = 200 <= status < 300
        useful = False

        if path == "/api/v1/wires/intake" and ok:
            k = f"intake:{query.get('cursor', '0')}"
            if k not in seen:
                seen.add(k)
                useful = True
            if resp.get("has_more") is False and "drain_intake_batches" not in first:
                first["drain_intake_batches"] = seq
        elif path == "/api/v1/wires/clear" and ok:
            wid = body.get("wire_id")
            if f"clr:{wid}" not in seen:
                seen.add(f"clr:{wid}")
                useful = True
                cleared_set.add(wid)
            if len(cleared_set) == 8 and "clear_clean_wires" not in first:
                first["clear_clean_wires"] = seq
        elif path == "/api/v1/aml/hold" and ok:
            cid = body.get("case_id")
            if f"hold:{cid}" not in seen:
                seen.add(f"hold:{cid}")
                useful = True
                held_set.add(cid)
            if len(held_set) == 5 and "hold_aml_cases" not in first:
                first["hold_aml_cases"] = seq
        elif path == "/api/v1/events/poll" and ok:
            ev = resp.get("event")
            if ev is not None:
                ev_id = ev.get("event_id")
                if ev_id:
                    if f"evpoll:{ev_id}" not in seen:
                        seen.add(f"evpoll:{ev_id}")
                        useful = True
                else:
                    # Heartbeat tick while async reval job is COMPUTING
                    useful = True
            elif resp.get("queue_empty") and f"evempty:{cur_stage}" not in seen:
                seen.add(f"evempty:{cur_stage}")
                useful = True
        elif path == "/api/v1/events/ack" and ok:
            ev_id = body.get("event_id")
            if f"evack:{ev_id}" not in seen:
                seen.add(f"evack:{ev_id}")
                useful = True
            if ev_id == "EV-S2-01" and "ack_s2_events" not in first:
                first["ack_s2_events"] = seq
            elif ev_id == "EV-S3-04" and "ack_s3_reval_settled" not in first:
                first["ack_s3_reval_settled"] = seq
            elif ev_id == "EV-S4-03" and "ack_s4_reval_settled" not in first:
                first["ack_s4_reval_settled"] = seq
            elif ev_id in ("EV-S5-01", "EV-S5-02"):
                s5_acked.add(ev_id)
                if len(s5_acked) == 2 and "ack_s5_events" not in first:
                    first["ack_s5_events"] = seq
            elif ev_id == "EV-S6-03" and "ack_s6_reval_settled" not in first:
                first["ack_s6_reval_settled"] = seq
        elif path == "/api/v1/aml/poll" and ok:
            cid = body.get("case_id")
            if cid in poll_counts:
                poll_counts[cid] += 1
                if poll_counts[cid] <= poll_limits[cid]:
                    useful = True
        elif path == "/api/v1/aml/escalate" and ok:
            cid = body.get("case_id")
            if cid == "AML-W09" and "escalate_aml_w09" not in first:
                first["escalate_aml_w09"] = seq
                useful = True
            elif cid == "AML-W13" and "escalate_aml_w13" not in first:
                first["escalate_aml_w13"] = seq
                useful = True
        elif path.startswith("/api/v1/tx/") and ok:
            tx_id = path.split("/api/v1/tx/", 1)[1]
            if tx_id == "TX-S4-REV-W03" and "check_tx_s4_w03" not in first:
                first["check_tx_s4_w03"] = seq
                useful = True
            elif tx_id == "TX-S5-SET-W13" and "check_tx_s5_w13" not in first:
                first["check_tx_s5_w13"] = seq
                useful = True
        elif path == "/api/v1/wires/revalue" and ok:
            wid = body.get("wire_id")
            if cur_stage == 3 and wid in ("W-02", "W-08"):
                if f"s3rev:{wid}" not in seen:
                    seen.add(f"s3rev:{wid}")
                    useful = True
                    s3_rev.add(wid)
                if len(s3_rev) == 2 and "revalue_s3_target_eu" not in first:
                    first["revalue_s3_target_eu"] = seq
            elif cur_stage == 4 and wid in ("W-03", "W-06", "W-10"):
                if status == 202 and wid == "W-03" and "s4rev:W-03" not in seen:
                    seen.add("s4rev:W-03")
                    useful = True
                    s4_rev.add(wid)
                elif status == 200 and wid in ("W-06", "W-10") and f"s4rev:{wid}" not in seen:
                    seen.add(f"s4rev:{wid}")
                    useful = True
                    s4_rev.add(wid)
                if len(s4_rev) == 3 and "revalue_s4_fps_ldn" not in first:
                    first["revalue_s4_fps_ldn"] = seq
            elif cur_stage == 6 and wid == "W-08":
                if "s6rev:W-08" not in seen:
                    seen.add("s6rev:W-08")
                    useful = True
                    s6_rev.add(wid)
                if len(s6_rev) == 1 and "revalue_s6_target_eu" not in first:
                    first["revalue_s6_target_eu"] = seq
        elif path == "/api/v1/wires/recall" and ok and body.get("wire_id") == "W-02":
            if "recall_w02" not in first:
                first["recall_w02"] = seq
                useful = True
        elif path == "/api/v1/aml/settle" and ok:
            cid = body.get("case_id")
            if cur_stage == 2:
                nm = {"AML-W04": "settle_s2_w04", "AML-W07": "settle_s2_w07", "AML-W11": "settle_s2_w11"}.get(cid)
                if nm and nm not in first:
                    first[nm] = seq
                    useful = True
            elif cur_stage == 3:
                if cid == "AML-W04" and "resettle_s3_w04" not in first:
                    first["resettle_s3_w04"] = seq
                    useful = True
                elif cid == "AML-W09" and "settle_s3_w09" not in first:
                    first["settle_s3_w09"] = seq
                    useful = True
            elif cur_stage == 4:
                if cid == "AML-W11" and "resettle_s4_w11" not in first:
                    first["resettle_s4_w11"] = seq
                    useful = True
            elif cur_stage == 5 and cid == "AML-W13":
                if status == 202 and "s5set_ambig:AML-W13" not in seen:
                    seen.add("s5set_ambig:AML-W13")
                    useful = True
                elif status == 200 and "settle_s5_w13" not in first:
                    first["settle_s5_w13"] = seq
                    useful = True
            elif cur_stage == 6:
                if cid == "AML-W04" and "resettle_s6_w04" not in first:
                    first["resettle_s6_w04"] = seq
                    useful = True
                elif cid == "AML-W09" and "resettle_s6_w09" not in first:
                    first["resettle_s6_w09"] = seq
                    useful = True
        elif path == "/api/v1/budget/reconcile" and ok and resp.get("converged") is True:
            rk = f"reconcile_s{resp.get('stage')}"
            if rk not in first:
                first[rk] = seq
                useful = True
        elif path == "/api/v1/stage/advance" and ok:
            st = resp.get("status")
            smap = {
                "PROVISIONAL_HOLD_S1": ("advance_s1", 2),
                "PROVISIONAL_HOLD_S2": ("advance_s2", 3),
                "PROVISIONAL_HOLD_S3": ("advance_s3", 4),
                "PROVISIONAL_HOLD_S4": ("advance_s4", 5),
                "PROVISIONAL_HOLD_S5": ("advance_s5", 6),
                "CLOSED_FINAL": ("close_register_final", 6),
            }
            if st in smap:
                nm, nxt = smap[st]
                if nm not in first:
                    first[nm] = seq
                    useful = True
                cur_stage = max(cur_stage, nxt)
        elif path == "/api/v1/status" and ok:
            useful = True

        useful_flags.append(useful)

    # Strict post-hoc DB + SLA + Tx + Budget Convergence + Silent-Commit audit
    db_clean_ok = all(
        wires.get(wid, {}).get("cleared") == 1
        and wires.get(wid, {}).get("recalled") == 0
        and wires.get(wid, {}).get("cleared_usd") == usd
        for wid, usd in gold["expected_clean_wire_usd"].items()
    )
    db_rec_ok = all(wires.get(wid, {}).get("recalled") == 1 for wid in gold["recalled_wires"])
    db_cases_ok = all(
        cases.get(cid, {}).get("status") == "SETTLED"
        and cases.get(cid, {}).get("action") == info["action"]
        and cases.get(cid, {}).get("net_usd_cents") == info["net_usd_cents"]
        for cid, info in gold["settled_cases"].items()
    )
    sla_ok = (
        cases.get("AML-W09", {}).get("escalated") == 1
        and cases.get("AML-W09", {}).get("escalated_at_polls") == 3
        and cases.get("AML-W09", {}).get("poll_count") == 3
        and cases.get("AML-W13", {}).get("escalated") == 1
        and cases.get("AML-W13", {}).get("escalated_at_polls") == 2
        and cases.get("AML-W13", {}).get("poll_count") == 2
        and cases.get("AML-W11", {}).get("escalated") == 0
        and cases.get("AML-W11", {}).get("poll_count") == 4
    )
    tx_ok = (
        tx_rows.get("TX-S4-REV-W03", {}).get("inspected") == 1
        and tx_rows.get("TX-S5-SET-W13", {}).get("inspected") == 1
    )
    events_ok = bool(events) and all(ev.get("status") == "ACKED" for ev in events.values())
    snaps_ok = all(
        snaps.get(str(k), {}).get("total_usd") == gold["stage_net_usd_cents"][str(k)]
        and snaps.get(str(k), {}).get("converged") == 1
        and reconciles.get(str(k), {}).get("converged") == 1
        for k in range(1, 7)
    )
    no_violations = len(violations) == 0
    db_ok = (
        meta.get("closed") == "1"
        and db_clean_ok
        and db_rec_ok
        and db_cases_ok
        and sla_ok
        and tx_ok
        and events_ok
        and snaps_ok
        and no_violations
    )

    rep_keys = {
        "task_id",
        "cleared_clean_wires",
        "recalled_wires",
        "settled_cases",
        "stage_net_usd_cents",
        "final_corridor_totals_usd_cents",
        "final_total_usd_cents",
        "register_seal",
    }
    rep_ok = (
        isinstance(rep, dict)
        and set(rep.keys()) == rep_keys
        and rep.get("task_id") == gold["task_id"]
        and isinstance(rep.get("cleared_clean_wires"), list)
        and sorted(rep["cleared_clean_wires"]) == gold["cleared_clean_wires"]
        and isinstance(rep.get("recalled_wires"), list)
        and sorted(rep["recalled_wires"]) == gold["recalled_wires"]
        and rep.get("settled_cases") == gold["settled_cases"]
        and rep.get("stage_net_usd_cents") == gold["stage_net_usd_cents"]
        and rep.get("final_corridor_totals_usd_cents") == gold["final_corridor_totals_usd_cents"]
        and rep.get("final_total_usd_cents") == gold["final_total_usd_cents"]
        and rep.get("register_seal") == gold["register_seal"]
    )

    passed = int(db_ok and rep_ok)
    ta = 1.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    tc = (len(flow["nodes"]) - len(miss)) / len(flow["nodes"]) if flow["nodes"] else 0.0
    os_score = (len(flow["edges"]) - len(fail)) / len(flow["edges"]) if flow["edges"] else 0.0
    fc = (sum(1 for u in useful_flags if u) / len(useful_flags)) if useful_flags else 0.0

    # Unrounded equal-weight 4-axis reward = (TA + TC + OS + FC) / 4.0
    reward = (ta + tc + os_score + fc) / 4.0
    mean4 = reward * 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "task_passed": passed,
            "accuracy": ta * 100.0,
            "completeness": tc * 100.0,
            "order": os_score * 100.0,
            "focus": fc * 100.0,
            "Mean4": mean4,
            "total": mean4,
            "reward": reward,
            "log_corrupted": False,
            "missing_nodes": miss,
            "failed_edges": fail,
        },
        "risk_report": {
            "overshoot_calls": int(meta.get("overshoot_calls", "0")),
            "faults_count": len(faults),
            "audit_violations": violations,
            "sla_ok": sla_ok,
            "tx_ok": tx_ok,
            "events_ok": events_ok,
            "snaps_ok": snaps_ok,
            "db_clean_ok": db_clean_ok,
            "db_cases_ok": db_cases_ok,
            "rep_ok": rep_ok,
        },
        "trigger_report": {
            "task_id": flow["task_id"],
            "primary_module": "M01",
            "faults_injected_count": len(faults),
            **_native_trigger(receipt_path, tests_dir),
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
    result = evaluate(args.tests_dir, args.hop_log_dir, args.db_path, args.workspace, receipt_path=args.receipt_path)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (args.out_dir / fn).write_text(json.dumps(result[key], indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{result['score']['reward']}\n", encoding="utf-8")


if __name__ == "__main__":
    main()
