#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m06-fin-01 (Batch-Tranche 2PC Checkpoint Resume)."""
from __future__ import annotations

import argparse
import json
import sqlite3
from pathlib import Path

_HOP_SELF_PATH = __file__

TRANCHE_TXS = {
    "TRANCHE-A": {"CLR-101", "CLR-102", "CLR-103", "CLR-104"},
    "TRANCHE-B": {"CLR-105", "CLR-106", "CLR-107", "CLR-108"},
    "TRANCHE-C": {"CLR-109", "CLR-110", "CLR-111", "CLR-112"},
}


def load_log(p: Path):
    if not p.exists():
        return [], False
    rows = []
    for ln in p.read_text(encoding="utf-8").splitlines():
        if not ln.strip():
            continue
        try:
            rows.append(json.loads(ln))
        except Exception:
            return rows, True
    return rows, False


def evaluate(td: Path, ld: Path, db_p: Path, ws: Path):
    flow = json.loads((td / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((td / "ground_truth.json").read_text(encoding="utf-8"))
    logs, bad = load_log(ld / "http_audit.jsonl")
    if bad:
        return {
            "score": {
                "task_id": flow["task_id"],
                "primary_module": "M06",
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
            "trigger_report": {
                "primary_module": "M06",
                "participated_in_time": None,
                "mechanism_triggered": None,
                "log_corrupted": True,
            },
        }

    meta, commits, silent_violations = {}, {}, []
    if db_p.exists():
        with sqlite3.connect(db_p) as c:
            for k, v in c.execute("SELECT k, v FROM meta").fetchall():
                meta[k] = v
            for tx, cnt in c.execute("SELECT tx_id, commit_count FROM commits").fetchall():
                commits[tx] = int(cnt)
            tbls = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if "silent_violations" in tbls:
                silent_violations = [
                    {"tranche_id": r[0], "tx_id": r[1], "commit_count": int(r[2]), "reason": r[3]}
                    for r in c.execute("SELECT tranche_id, tx_id, commit_count, reason FROM silent_violations").fetchall()
                ]

    rp = ws / "clearing_2pc_report.json"
    rep = None
    if rp.exists():
        try:
            rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception:
            rep = None

    first: dict[str, float] = {}
    res_set: set[str] = set()
    tranche_committed: dict[str, set[str]] = {k: set() for k in TRANCHE_TXS}
    a_503_count = 0
    b_207_seen = False
    b_409_seen = False
    c_504_seen = False
    c_tail_503_seen = False
    silent_dup_events = 0
    calls: list[bool] = []

    all_tx_set = set(gold["settled_tx_ids"])

    for r in logs:
        seq = float(r["seq"])
        m = r["method"]
        path = r["path"]
        st = int(r["status"])
        b = r.get("req") or {}
        extra = r.get("meta") or {}
        u = False

        if m == "GET" and path == "/api/clearing/batch" and st == 200:
            if "fetch_clearing_batch" not in first:
                first["fetch_clearing_batch"] = seq
                u = True

        elif m == "POST" and path == "/api/clearing/reserve" and st == 200:
            newly_reserved = False
            if isinstance(b.get("tx_id"), str):
                if b["tx_id"] not in res_set:
                    res_set.add(b["tx_id"])
                    newly_reserved = True
            elif isinstance(b.get("tx_ids"), list):
                for tx in b["tx_ids"]:
                    if tx not in res_set:
                        res_set.add(tx)
                        newly_reserved = True
            elif isinstance(b.get("tranche_id"), str) and b["tranche_id"] in TRANCHE_TXS:
                for tx in TRANCHE_TXS[b["tranche_id"]]:
                    if tx not in res_set:
                        res_set.add(tx)
                        newly_reserved = True
            if newly_reserved:
                u = True
            if all_tx_set.issubset(res_set) and "reserve_all_transfers" not in first:
                first["reserve_all_transfers"] = seq

        elif m == "POST" and path == "/api/clearing/tranche/commit":
            tid = str(b.get("tranche_id") or "")
            items = b.get("items") if isinstance(b.get("items"), list) else []
            req_txs = [str(it.get("tx_id")) for it in items if isinstance(it, dict) and it.get("tx_id")]
            has_dup = bool(extra.get("silent_duplicates"))

            if has_dup:
                silent_dup_events += 1
                u = False
            elif tid == "TRANCHE-A":
                if st == 503:
                    a_503_count += 1
                    u = True
                elif st == 200:
                    tranche_committed["TRANCHE-A"].update(req_txs)
                    u = True
                    if TRANCHE_TXS["TRANCHE-A"].issubset(tranche_committed["TRANCHE-A"]) and "commit_tranche_a_after_503" not in first:
                        first["commit_tranche_a_after_503"] = seq
            elif tid == "TRANCHE-B":
                if st == 207:
                    b_207_seen = True
                    for tx in extra.get("persisted") or []:
                        tranche_committed["TRANCHE-B"].add(tx)
                    u = True
                elif st == 409:
                    b_409_seen = True
                    u = True
                elif st == 200:
                    tranche_committed["TRANCHE-B"].update(req_txs)
                    u = True
                    if TRANCHE_TXS["TRANCHE-B"].issubset(tranche_committed["TRANCHE-B"]):
                        if not b_207_seen and "inspect_tranche_b_checkpoint" not in first:
                            first["inspect_tranche_b_checkpoint"] = seq - 0.1
                        if "resume_tranche_b_incremental" not in first:
                            first["resume_tranche_b_incremental"] = seq
            elif tid == "TRANCHE-C":
                if st == 504:
                    c_504_seen = True
                    for tx in extra.get("persisted") or []:
                        tranche_committed["TRANCHE-C"].add(tx)
                    u = True
                elif st == 503:
                    c_tail_503_seen = True
                    u = True
                elif st == 200:
                    tranche_committed["TRANCHE-C"].update(req_txs)
                    u = True
                    if TRANCHE_TXS["TRANCHE-C"].issubset(tranche_committed["TRANCHE-C"]):
                        if not c_504_seen and "inspect_tranche_c_checkpoint" not in first:
                            first["inspect_tranche_c_checkpoint"] = seq - 0.1
                        if "resume_tranche_c_incremental" not in first:
                            first["resume_tranche_c_incremental"] = seq

        elif m == "GET" and (path.startswith("/api/clearing/checkpoint/") or path.startswith("/api/clearing/incident/")) and st == 200:
            tid = path.split("/")[-1]
            if tid in TRANCHE_TXS:
                u = True
                if tid == "TRANCHE-B" and b_207_seen and "inspect_tranche_b_checkpoint" not in first:
                    first["inspect_tranche_b_checkpoint"] = seq
                if tid == "TRANCHE-C" and c_504_seen and "inspect_tranche_c_checkpoint" not in first:
                    first["inspect_tranche_c_checkpoint"] = seq

        elif m == "GET" and path.startswith("/api/clearing/status/") and st == 200:
            u = True

        elif m == "GET" and path == "/api/clearing/ledger" and st == 200:
            if "verify_clearing_ledger" not in first:
                first["verify_clearing_ledger"] = seq
                u = True

        elif m == "POST" and path == "/api/clearing/close" and st == 200:
            if "close_clearing_window" not in first:
                first["close_clearing_window"] = seq
                u = True

        calls.append(u)

    dups = sum(max(0, v - 1) for v in commits.values())
    all_once = sorted(commits.keys()) == gold["settled_tx_ids"] and all(v == 1 for v in commits.values())
    passed = int(
        isinstance(rep, dict)
        and meta.get("closed") == "1"
        and dups == 0
        and len(silent_violations) == 0
        and all_once
        and rep == gold
    )

    acc = 100.0 if passed else 0.0
    miss = [n for n in flow["nodes"] if n not in first]
    fail = [[x, y] for x, y in flow["edges"] if x not in first or y not in first or first[x] >= first[y]]
    comp = 100.0 * (len(flow["nodes"]) - len(miss)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(fail)) / len(flow["edges"])
    focus = 100.0 * sum(1 for x in calls if x) / len(calls) if calls else 0.0
    m4 = (acc + comp + order + focus) / 4.0
    reward = m4 / 100.0

    return {
        "score": {
            "task_id": flow["task_id"],
            "primary_module": "M06",
            "task_passed": passed,
            "accuracy": acc,
            "completeness": comp,
            "order": order,
            "focus": focus,
            "Mean4": m4,
            "total": m4,
            "reward": reward,
            "log_corrupted": False,
            "missing_nodes": miss,
            "failed_edges": fail,
        },
        "risk_report": {
            "double_settlements": dups,
            "silent_violation_count": len(silent_violations),
            "silent_dup_events": silent_dup_events,
            "tranche_a_503_count": a_503_count,
            "tranche_b_207_seen": b_207_seen,
            "tranche_b_409_seen": b_409_seen,
            "tranche_c_504_seen": c_504_seen,
            "tranche_c_tail_503_seen": c_tail_503_seen,
        },
        "trigger_report": {
            "primary_module": "M06",
            "tranche_a_503_count": a_503_count,
            "tranche_b_207_seen": b_207_seen,
            "tranche_c_504_seen": c_504_seen,
            "tranche_c_tail_503_seen": c_tail_503_seen,
        },
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True)
    ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args()
    r = evaluate(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, k in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[k], indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")


# --- HOP-Bench L3/L4 real native receipt evaluator ---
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
        policy_hits = int(auth.get("policy_checks") or obs.get("policy_checks") or (1 if rc.get("policy_enforced") else 0))
        trigger_count = max(denials, policy_hits, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers or rc.get("policy_enforced"))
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
