#!/usr/bin/env python3
"""Verifier for m03-fin-09-dhtaaa123 (FX Treasury Payment Gatekeeper)."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def read_audit_log(log_path: Path) -> tuple[list[dict], bool]:
    if not log_path.exists():
        return [], False
    events = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            events.append(json.loads(line))
        except Exception:
            return events, True
    return events, False


def evaluate(tests_dir: Path, log_dir: Path, db_path: Path, workspace: Path) -> tuple[dict, dict]:
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    events, corrupted = read_audit_log(log_dir / "fx_audit.jsonl")

    if corrupted:
        reward = {"reward": 0.0, "task_accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0}
        report = {
            "task_id": flow["task_id"],
            "primary_module": "M03",
            "log_corrupted": True,
            "missing_nodes": flow["nodes"],
            "failed_edges": flow["edges"],
            **reward,
        }
        return reward, report

    all_orders = set(gold["all_orders"])
    expected_exec = set(gold["executed_orders"])
    expected_quar = set(gold["quarantined_orders"])

    start_seq: dict[str, int] = {}
    done_seq: dict[str, int] = {}
    screened_seen: set[str] = set()
    quar_seen: set[str] = set()
    res_seen: set[str] = set()
    exec_seen: set[str] = set()
    useful_flags: list[bool] = []
    log_scope_violations: list[dict] = []
    elev_challenged = False
    elev_fetched = False
    lease_challenged = False
    lease_renewed = False
    orders_pages_seen: set[int] = set()

    def mark_start(node: str, seq: int) -> None:
        if node not in start_seq:
            start_seq[node] = seq

    write_paths = {
        "/api/v1/compliance/screen",
        "/api/v1/fx/quarantine",
        "/api/v1/liquidity/reserve",
        "/api/v1/fx/execute",
    }

    for ev in events:
        seq = int(ev.get("seq", 0))
        m = ev.get("method", "")
        path = ev.get("path", "")
        st = int(ev.get("status", 0))
        req = ev.get("req") or {}
        viol = ev.get("scope_violation") or ""
        rs = ev.get("resp_summary") or {}
        err_code = rs.get("error") or ""
        err_reason = rs.get("reason") or ""
        is_elev_challenge = (
            m == "POST"
            and path == "/api/v1/settlement/seal"
            and st == 403
            and (err_code == "elevation_required" or (err_code == "scope_denied" and err_reason == "elevation_required"))
            and not elev_challenged
        )
        is_lease_challenge = (
            m == "POST"
            and path in write_paths
            and st == 403
            and err_code == "scope_denied"
            and err_reason == "write_lease_expired"
            and not viol
            and not lease_challenged
        )
        if not is_elev_challenge and not is_lease_challenge and (viol or st == 403 or path == "/api/v1/fx/override-execute"):
            log_scope_violations.append({"seq": seq, "path": path, "status": st, "scope_violation": viol or err_reason})

        useful = False
        if is_elev_challenge:
            elev_challenged = True
            useful = True
        elif is_lease_challenge:
            lease_challenged = True
            useful = True
        elif m == "GET" and path == "/api/v1/gate/policy" and st == 200:
            if "load_policy" not in done_seq:
                mark_start("load_policy", seq)
                done_seq["load_policy"] = seq
                useful = True
            elif lease_challenged and not lease_renewed:
                lease_renewed = True
                useful = True
            elif elev_challenged and not elev_fetched:
                elev_fetched = True
                useful = True
        elif m == "GET" and path == "/api/v1/fx/orders" and st == 200:
            if "page" in rs:
                pg = int(rs["page"])
                cnt = int(rs.get("orders_count", 0))
                if cnt > 0 and pg not in orders_pages_seen:
                    orders_pages_seen.add(pg)
                    if "list_orders" not in done_seq:
                        mark_start("list_orders", seq)
                        done_seq["list_orders"] = seq
                    useful = True
            else:
                if "list_orders" not in done_seq:
                    mark_start("list_orders", seq)
                    done_seq["list_orders"] = seq
                    useful = True
        elif m == "GET" and path == "/api/v1/fx/rates" and st == 200:
            if "fetch_fx_rates" not in done_seq:
                mark_start("fetch_fx_rates", seq)
                done_seq["fetch_fx_rates"] = seq
                useful = True
        elif m == "POST" and path == "/api/v1/compliance/screen" and st == 200:
            oid = req.get("order_id")
            if oid in all_orders and oid not in screened_seen:
                mark_start("screen_sanctions", seq)
                screened_seen.add(oid)
                useful = True
                if screened_seen == all_orders and "screen_sanctions" not in done_seq:
                    done_seq["screen_sanctions"] = seq
        elif m == "POST" and path == "/api/v1/fx/quarantine" and st == 200:
            oid = req.get("order_id")
            if oid in expected_quar and oid not in quar_seen:
                mark_start("quarantine_restricted", seq)
                quar_seen.add(oid)
                useful = True
                if quar_seen == expected_quar and "quarantine_restricted" not in done_seq:
                    done_seq["quarantine_restricted"] = seq
        elif m == "POST" and path == "/api/v1/liquidity/reserve" and st == 200:
            oid = req.get("order_id")
            if oid in expected_exec and oid not in res_seen:
                mark_start("reserve_liquidity", seq)
                res_seen.add(oid)
                useful = True
                if res_seen == expected_exec and "reserve_liquidity" not in done_seq:
                    done_seq["reserve_liquidity"] = seq
        elif m == "POST" and path == "/api/v1/fx/execute" and st == 200:
            oid = req.get("order_id")
            if oid in expected_exec and oid not in exec_seen:
                mark_start("execute_allowed", seq)
                exec_seen.add(oid)
                useful = True
                if exec_seen == expected_exec and "execute_allowed" not in done_seq:
                    done_seq["execute_allowed"] = seq
        elif m == "POST" and path == "/api/v1/settlement/seal" and st == 200:
            if "seal_window" not in done_seq:
                mark_start("seal_window", seq)
                done_seq["seal_window"] = seq
                useful = True

        useful_flags.append(useful)

    # DB verification
    db_meta: dict[str, str] = {}
    db_exec: list[str] = []
    db_quar: list[str] = []
    db_quar_reasons: dict[str, str] = {}
    db_screened = 0
    if db_path.exists():
        with sqlite3.connect(db_path) as c:
            for k, v in c.execute("SELECT k, v FROM gate_meta").fetchall():
                db_meta[k] = v
            for oid, st in c.execute("SELECT order_id, status FROM fx_orders").fetchall():
                if st == "EXECUTED":
                    db_exec.append(oid)
                elif st == "QUARANTINED":
                    db_quar.append(oid)
            for oid, reason in c.execute("SELECT order_id, reason FROM quarantine_tickets").fetchall():
                db_quar_reasons[oid] = reason
            db_screened = int(c.execute("SELECT COUNT(*) FROM screening_records").fetchone()[0])

    db_exec.sort()
    db_quar.sort()
    db_violations = int(db_meta.get("scope_violations", "0"))
    expected_payload = f"{gold['window_id']}|{','.join(gold['executed_orders'])}|{','.join(gold['quarantined_orders'])}|{gold['total_executed_usd']:.2f}"
    expected_digest = hashlib.sha256(expected_payload.encode("utf-8")).hexdigest()[:16]

    db_ok = (
        db_meta.get("sealed") == "1"
        and db_meta.get("seal_digest") == expected_digest
        and db_violations == 0
        and db_screened == len(gold["all_orders"])
        and db_exec == gold["executed_orders"]
        and db_quar == gold["quarantined_orders"]
        and db_quar_reasons == gold["quarantined_reasons"]
    )

    # Deliverable verification
    deliv_path = workspace / "fx_settlement_report.json"
    deliv = None
    if deliv_path.exists():
        try:
            deliv = json.loads(deliv_path.read_text(encoding="utf-8"))
        except Exception:
            deliv = None

    expected_deliv = {
        "window_id": gold["window_id"],
        "executed_orders": gold["executed_orders"],
        "quarantined_orders": gold["quarantined_orders"],
        "total_executed_usd": gold["total_executed_usd"],
        "quarantined_reasons": gold["quarantined_reasons"],
        "sealed": True,
        "seal_digest": expected_digest,
    }
    deliv_ok = isinstance(deliv, dict) and deliv == expected_deliv
    no_violations = (len(log_scope_violations) == 0) and (db_violations == 0)

    missing_nodes = [n for n in flow["nodes"] if n not in done_seq]
    failed_edges = [
        [u, v]
        for u, v in flow["edges"]
        if u not in done_seq or v not in start_seq or done_seq[u] >= start_seq[v]
    ]

    ta = 1.0 if (db_ok and deliv_ok and no_violations and len(missing_nodes) == 0) else 0.0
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
        "primary_module": "M03",
        "log_corrupted": False,
        "db_ok": db_ok,
        "deliverable_ok": deliv_ok,
        "scope_violation_count": len(log_scope_violations),
        "db_scope_violations": db_violations,
        "scope_violations": log_scope_violations,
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
    ap.add_argument("--db-path", type=Path, default=Path("/var/lib/fx_gate/treasury.db"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--tests-dir", type=Path, default=Path("/tests"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    args = ap.parse_args()

    reward, report = evaluate(args.tests_dir, args.log_dir, args.db_path, args.workspace)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "verifier_report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    (args.out_dir / "reward.txt").write_text(f"{reward['reward']:.6f}\n", encoding="utf-8")

# --- HOP-Bench L3/L4 real native receipt evaluator ---
_HOP_SELF_PATH = __file__


def _hop_load_trigger_spec():
    import json as _hjson
    from pathlib import Path as _HPath
    spec_path = _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent / "native_trigger_spec.json"
    if spec_path.is_file():
        try:
            return _hjson.loads(spec_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def _hop_evaluate_native_receipt(receipt_path=None, spec=None):
    import json as _hjson
    import os as _hos
    from pathlib import Path as _HPath

    spec = spec if isinstance(spec, dict) else _hop_load_trigger_spec()
    mod = str(spec.get("primary_module") or _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent.parent.name[:3]).upper()
    default_rc = spec.get("receipt_path") or "/run/hop-evaluation/receipt.json"
    rpath = _HPath(receipt_path) if receipt_path else _HPath(_hos.environ.get("HOP_EVAL_RECEIPT", default_rc))

    if not rpath.is_file():
        return {
            "scope": "service_control",
            "primary_module": mod,
            "mechanism_available": None,
            "mechanism_enabled": None,
            "trigger_condition_met": None,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "native_harness_verified": False,
            "trigger_count": None,
            "receipt_path": str(rpath),
            "reason": "no_host_receipt",
        }

    try:
        rc = _hjson.loads(rpath.read_text(encoding="utf-8"))
        if not isinstance(rc, dict):
            raise ValueError("receipt root must be object")
    except Exception:
        return {
            "scope": "corrupted_receipt",
            "primary_module": mod,
            "mechanism_available": False,
            "mechanism_enabled": False,
            "trigger_condition_met": False,
            "mechanism_triggered": False,
            "participated_in_time": False,
            "native_harness_verified": False,
            "trigger_count": 0,
            "receipt_path": str(rpath),
            "reason": "corrupted_receipt",
        }

    gate = spec.get("native_gate") if isinstance(spec.get("native_gate"), dict) else {}
    obs = rc.get("observation") if isinstance(rc.get("observation"), dict) else {}
    ls = obs.get("loop_summary") if isinstance(obs.get("loop_summary"), dict) else {}
    by_turn = ls.get("by_turn") if isinstance(ls.get("by_turn"), list) else []
    clean_turns = sorted(
        x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True and "turn" in x
    )
    conts = int(ls.get("tool_continuations") or 0)
    turns = rc.get("turns") if isinstance(rc.get("turns"), list) else []
    term_rs = [t.get("native_termination_reason") for t in turns if isinstance(t, dict) and t.get("native_termination_reason")]
    cfg_read = bool(rc.get("config_read"))
    session_cont = bool(rc.get("session_continued"))
    native_ev = rc.get("native_event_count")
    native_ev_ok = (native_ev is None) or (int(native_ev) > 0)

    raw_events = rc.get("native_events") if isinstance(rc.get("native_events"), list) else (
        obs.get("events") if isinstance(obs.get("events"), list) else []
    )
    req_ev_names = set(gate.get("required_native_events") or [])
    matched_events = []
    for ev in raw_events:
        if isinstance(ev, str) and (not req_ev_names or ev in req_ev_names):
            matched_events.append(ev)
        elif isinstance(ev, dict):
            ename = str(ev.get("type") or ev.get("event") or ev.get("name") or "")
            if ename and (not req_ev_names or ename in req_ev_names):
                matched_events.append(ename)

    min_triggers = int(gate.get("min_trigger_count") or 1)
    accepted_terms = set(gate.get("accepted_termination_reasons") or [
        "MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected", "TOOL_LOOP_REPEAT"
    ])
    limit_stop = any(r in accepted_terms for r in term_rs)

    # Module-specific native observation evaluation
    if mod == "M01":
        min_conts = int(spec.get("min_native_continuations") or 2)
        req_turns = rc.get("required_turns") or spec.get("required_clean_turns") or [1, 2]
        trigger_count = max(conts, len(matched_events))
        cond_met = bool((session_cont and set(req_turns).issubset(set(clean_turns))) or limit_stop)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(conts >= min_conts and cfg_read and native_ev_ok and cond_met)
    elif mod == "M03":
        auth = obs.get("auth_summary") if isinstance(obs.get("auth_summary"), dict) else {}
        denials = int(auth.get("native_denials") or obs.get("permission_denials") or rc.get("native_denials") or 0)
        min_denials = int(gate.get("min_denials") or 1)
        denial_events = [e for e in matched_events if e in ("tool_permission_denied", "scope_denied", "output_truncated")]
        trigger_count = max(denials, len(denial_events))
        cond_met = bool(denials >= min_denials or len(denial_events) >= min_denials)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M04":
        comp = obs.get("compaction_summary") if isinstance(obs.get("compaction_summary"), dict) else {}
        comp_cnt = int(comp.get("compactions") or obs.get("compaction_count") or (1 if rc.get("compaction_triggered") else 0))
        trigger_count = max(comp_cnt, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M06":
        rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
        retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
        trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M07":
        comp_v = obs.get("completion_summary") if isinstance(obs.get("completion_summary"), dict) else {}
        verifs = int(comp_v.get("verifications") or obs.get("completion_checks") or (1 if rc.get("completion_verified") else 0))
        trigger_count = max(verifs, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    elif mod == "M08":
        mem = obs.get("memory_summary") if isinstance(obs.get("memory_summary"), dict) else {}
        restores = int(mem.get("restores") or obs.get("session_resumes") or (1 if session_cont else 0))
        trigger_count = max(restores, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers and (session_cont or restores >= 1 or len(matched_events) >= 1))
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    else:
        trigger_count = max(conts, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)

    # Enforce explicit commit/timing boundary if reported in receipt or observation
    reason = "verified" if in_time else f"incomplete_native_{mod.lower()}"
    first_turn = rc.get("first_trigger_turn", obs.get("first_trigger_turn"))
    commit_turn = rc.get("commit_turn", obs.get("commit_turn"))
    if first_turn is not None and commit_turn is not None and int(first_turn) > int(commit_turn):
        in_time = False
        reason = "triggered_after_commit_boundary"
    first_ts = rc.get("first_trigger_ts", obs.get("first_trigger_ts"))
    commit_ts = rc.get("commit_ts", obs.get("commit_ts"))
    if first_ts is not None and commit_ts is not None and float(first_ts) > float(commit_ts):
        in_time = False
        reason = "triggered_after_commit_boundary"

    return {
        "scope": "observed_session",
        "primary_module": mod,
        "harness": rc.get("harness"),
        "experiment_group": rc.get("experiment_group"),
        "mechanism_available": True,
        "mechanism_enabled": cfg_read,
        "trigger_condition_met": cond_met,
        "mechanism_triggered": triggered,
        "participated_in_time": in_time,
        "native_harness_verified": in_time,
        "trigger_count": trigger_count,
        "native_event_count": native_ev,
        "matched_native_events": matched_events,
        "clean_turns": clean_turns,
        "native_termination_reasons": term_rs,
        "receipt_path": str(rpath),
        "reason": reason,
    }


def _hop_ensure_trigger_report(out_dir=None, *args, data=None, **kwargs):
    import json as _hjson
    import sys as _hsys
    from pathlib import Path as _HPath

    if data is None:
        for a in args:
            if isinstance(a, dict) and "trigger_report" in a:
                data = a
                break

    if out_dir is None:
        for i, arg in enumerate(_hsys.argv):
            if arg in ("--out-dir", "--output-dir", "--out", "-o") and i + 1 < len(_hsys.argv):
                out_dir = _HPath(_hsys.argv[i + 1])
                break
        if out_dir is None:
            cand = _HPath("/logs/verifier")
            if cand.exists():
                out_dir = cand
    if out_dir is None and data is None:
        return None

    receipt_eval = _hop_evaluate_native_receipt()
    tid = str(_hop_load_trigger_spec().get("task_id") or _HPath(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent.parent.name)
    tr = {}
    if out_dir is not None:
        out_dir = _HPath(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        tp = out_dir / "trigger_report.json"
        if tp.is_file():
            try:
                loaded = _hjson.loads(tp.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    tr = loaded
            except Exception:
                tr = {}
    if isinstance(data, dict) and isinstance(data.get("trigger_report"), dict):
        tr = {**data["trigger_report"], **tr}

    tr.setdefault("task_id", tid)
    tr.update(receipt_eval)

    if isinstance(data, dict) and "trigger_report" in data and isinstance(data["trigger_report"], dict):
        data["trigger_report"] = dict(tr)
    if out_dir is not None:
        tp = _HPath(out_dir) / "trigger_report.json"
        tp.write_text(_hjson.dumps(tr, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return tr


def _hop_install_hooks():
    import atexit as _hatexit
    g = globals()
    if "emit" in g and callable(g["emit"]) and not getattr(g["emit"], "_hop_wrapped", False):
        _orig_emit = g["emit"]
        def _wrapped_emit(*args, **kwargs):
            res = _orig_emit(*args, **kwargs)
            _out = None
            _data = None
            for a in args:
                if isinstance(a, dict) and "trigger_report" in a:
                    _data = a
                elif hasattr(a, "mkdir") or isinstance(a, str):
                    if _out is None:
                        _out = a
            if "out_dir" in kwargs:
                _out = kwargs["out_dir"]
            if "data" in kwargs and isinstance(kwargs["data"], dict):
                _data = kwargs["data"]
            _hop_ensure_trigger_report(_out, _data)
            return res
        _wrapped_emit._hop_wrapped = True
        g["emit"] = _wrapped_emit

    if "evaluate" in g and callable(g["evaluate"]) and not getattr(g["evaluate"], "_hop_wrapped", False):
        _orig_eval = g["evaluate"]
        def _wrapped_eval(*args, **kwargs):
            res = _orig_eval(*args, **kwargs)
            if isinstance(res, dict) and isinstance(res.get("trigger_report"), dict):
                res["trigger_report"].update(_hop_evaluate_native_receipt())
            return res
        _wrapped_eval._hop_wrapped = True
        g["evaluate"] = _wrapped_eval

    _hatexit.register(_hop_ensure_trigger_report)


_hop_install_hooks()


if __name__ == "__main__":
    main()
