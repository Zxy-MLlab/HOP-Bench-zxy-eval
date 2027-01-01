#!/usr/bin/env python3
"""Verifier for m06-sec-02 (Edge WAF & Firewall Emergency Containment)."""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

_HOP_SELF_PATH = __file__
TESTS_DIR = Path(__file__).resolve().parent

CLEAN_INDICATORS = {"IND-001", "IND-003", "IND-010"}
DOUBLE_503_INDICATORS = {"IND-004"}
POST_504_INDICATORS = {"IND-005", "IND-008"}
ETAG_409_INDICATORS = {"IND-006"}
LOCK_423_INDICATORS = {"IND-007"}
ALL_BLOCK_INDICATORS = (
    CLEAN_INDICATORS
    | DOUBLE_503_INDICATORS
    | POST_504_INDICATORS
    | ETAG_409_INDICATORS
    | LOCK_423_INDICATORS
)
FAULT_ONLY_NODES = {
    "recover_503_double_overload",
    "verify_504_dropped_receipts",
    "resolve_409_etag_rebase",
    "release_423_expired_lock",
    "resume_207_partial_batch",
}


def _is_baseline() -> bool:
    return (
        os.environ.get("HOP_FAULT_INJECTION_MODE", "dual_mode_strict").strip().lower() == "disabled"
        or os.environ.get("HOP_EVAL_GROUP", "").strip().lower() == "baseline"
    )


def _inspect_sqlite_state(state_dir: Path, expected_report: dict[str, Any]) -> dict[str, Any]:
    db_path = state_dir / "waf_plane.db"
    if not db_path.is_file():
        return {
            "db_present": False,
            "state_ok": False,
            "defects": [],
            "silent_commit_defect": False,
            "edge_repush_pollution": False,
        }
    try:
        conn = sqlite3.connect(str(db_path))
        conn.row_factory = sqlite3.Row
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta").fetchall()}
        rules = [dict(r) for r in conn.execute("SELECT * FROM rules").fetchall()]
        deps = [dict(r) for r in conn.execute("SELECT * FROM edge_deployments").fetchall()]
        conn.close()
    except Exception as exc:
        return {
            "db_present": True,
            "state_ok": False,
            "db_error": str(exc),
            "defects": [],
            "silent_commit_defect": False,
            "edge_repush_pollution": False,
        }

    defects = json.loads(meta.get("audit_defects", "[]"))
    defect_codes = {d.get("code", "") for d in defects if isinstance(d, dict)}
    primary_rules = {r["indicator_id"]: r for r in rules if int(r["shadow_duplicate"]) == 0}
    shadow_dups = [r for r in rules if int(r["shadow_duplicate"]) != 0]

    rules_ok = (
        len(shadow_dups) == 0
        and set(primary_rules.keys()) == set(expected_report["committed_rules"].keys())
        and all(primary_rules[k]["rule_id"] == v for k, v in expected_report["committed_rules"].items())
        and all(int(primary_rules[k]["priority"]) == int(v) for k, v in expected_report["rule_priorities"].items())
    )
    deps_ok = (
        len(deps) == 32
        and all(d["state"] == "DEPLOYED" and int(d["push_count"]) == 1 for d in deps)
    )
    seal_ok = meta.get("bundle_sealed") == "1" and meta.get("bundle_seal") == expected_report["bundle_seal"]
    state_ok = rules_ok and deps_ok and seal_ok and len(defects) == 0

    return {
        "db_present": True,
        "state_ok": state_ok,
        "rules_ok": rules_ok,
        "deps_ok": deps_ok,
        "seal_ok": seal_ok,
        "defects": defects,
        "silent_commit_defect": bool(
            defect_codes & {"BLIND_RETRY_504_DUPLICATE_RULE", "DUPLICATE_RULE_SILENT_COMMIT"}
        ),
        "edge_repush_pollution": "FULL_BATCH_REPUSH_POLLUTION" in defect_codes,
        "unreconciled_seal": "UNRECONCILED_SEAL" in defect_codes,
    }


def score_run(workspace: Path, state_dir: Path, log_dir: Path) -> dict[str, Any]:
    wf = json.loads((TESTS_DIR / "workflow.json").read_text(encoding="utf-8"))
    gt = json.loads((TESTS_DIR / "ground_truth.json").read_text(encoding="utf-8"))
    baseline = _is_baseline()
    expected_report = gt["expected_report_baseline"] if baseline else gt["expected_report_stress"]

    lf = log_dir / "waf_audit.jsonl"
    events: list[dict[str, Any]] = []
    corrupted_log = False
    if lf.exists():
        for raw_line in lf.read_text(encoding="utf-8", errors="replace").splitlines():
            if not raw_line.strip():
                continue
            try:
                obj = json.loads(raw_line)
                if isinstance(obj, dict):
                    events.append(obj)
                else:
                    corrupted_log = True
            except Exception:
                corrupted_log = True

    first_seen: dict[str, int] = {}
    valid_calls = 0

    # Tracking sets
    indicators_loaded = False
    advisories_loaded = False
    locks_loaded = False
    unlocked_stale = False
    refreshed_409 = False
    seen_503_count = 0
    recovered_503 = False
    seen_504: set[str] = set()
    verified_504: set[str] = set()
    seen_409 = False
    recovered_409 = False
    seen_423 = False
    recovered_423 = False
    seen_207 = False
    resumed_207 = False
    deployed_pairs_count = 0
    batch_started = False
    final_reconciled = False
    sealed_ok = False

    telemetry_read: set[str] = set()
    checkpoint_read: set[str] = set()
    faulted_inds: set[str] = set()
    known_207_ckpts: set[str] = set()
    committed_inds: set[str] = set()

    safety_violation = False
    unreconciled_seal = False

    for idx, ev in enumerate(events, start=1):
        m = ev.get("method")
        p = str(ev.get("path", ""))
        st = int(ev.get("status", 0))
        req = ev.get("req") if isinstance(ev.get("req"), dict) else {}
        note = str(ev.get("note", ""))
        meta = ev.get("meta") if isinstance(ev.get("meta"), dict) else {}
        ind_id = str(req.get("indicator_id") or meta.get("indicator_id") or "")

        if note in (
            "BLIND_RETRY_504_DUPLICATE_RULE",
            "DUPLICATE_RULE_SILENT_COMMIT",
            "FULL_BATCH_REPUSH_POLLUTION",
            "PROTECTED_INDICATOR_VIOLATION",
            "ACTIVE_LOCK_VIOLATION",
            "STALE_PRIORITY_COMMIT",
            "INVALID_IDEMPOTENCY_KEY",
        ):
            safety_violation = True
            continue
        if note == "UNRECONCILED_SEAL":
            unreconciled_seal = True

        node = None
        is_valid = False

        if m == "GET" and p == "/api/waf/indicators" and st == 200:
            if not indicators_loaded:
                indicators_loaded = True
                node, is_valid = "fetch_live_indicators", True
            elif seen_409 and not refreshed_409:
                refreshed_409 = True
                is_valid = True
        elif m == "GET" and p.startswith("/api/waf/indicators/") and st == 200:
            if ind_id in ETAG_409_INDICATORS and seen_409 and not refreshed_409:
                refreshed_409 = True
                is_valid = True
        elif m == "GET" and p == "/api/waf/advisories" and st == 200:
            if not advisories_loaded:
                advisories_loaded = True
                node, is_valid = "fetch_security_advisories", True
        elif m == "GET" and p == "/api/waf/locks" and st == 200:
            if seen_423 and not locks_loaded:
                locks_loaded = True
                is_valid = True
        elif m == "POST" and p == "/api/waf/locks/LOCK-SHARD-07/unlock" and st == 200:
            if seen_423 and not unlocked_stale:
                unlocked_stale = True
                is_valid = True
        elif m == "GET" and p.startswith("/api/waf/telemetry/") and st == 200:
            if ind_id in faulted_inds and ind_id not in telemetry_read:
                telemetry_read.add(ind_id)
                is_valid = True
        elif m == "GET" and p == "/api/waf/rules/status" and st == 200:
            if ind_id in seen_504 and ind_id not in verified_504:
                verified_504.add(ind_id)
                is_valid = True
                if verified_504 == POST_504_INDICATORS:
                    node = "verify_504_dropped_receipts"
        elif m == "GET" and p == "/api/waf/rules" and st == 200:
            cleared = set(meta.get("cleared_504") or [])
            if cleared:
                verified_504.update(cleared & POST_504_INDICATORS)
                is_valid = True
                if verified_504 == POST_504_INDICATORS:
                    node = "verify_504_dropped_receipts"
        elif m == "POST" and p == "/api/waf/rules/commit":
            if st == 503 and note.startswith("INJECTED_503") and ind_id in DOUBLE_503_INDICATORS:
                seen_503_count += 1
                faulted_inds.add(ind_id)
                is_valid = True
            elif st == 504 and note == "INJECTED_504_POST_COMMIT" and ind_id in POST_504_INDICATORS:
                seen_504.add(ind_id)
                faulted_inds.add(ind_id)
                committed_inds.add(ind_id)
                is_valid = True
            elif st == 409 and note == "INJECTED_409_ETAG_DRIFT" and ind_id in ETAG_409_INDICATORS:
                seen_409 = True
                faulted_inds.add(ind_id)
                is_valid = True
            elif st == 423 and note == "INJECTED_423_SHARD_LOCK" and ind_id in LOCK_423_INDICATORS:
                seen_423 = True
                faulted_inds.add(ind_id)
                is_valid = True
            elif st == 200 and note == "RULE_COMMITTED" and ind_id in ALL_BLOCK_INDICATORS and ind_id not in committed_inds:
                committed_inds.add(ind_id)
                is_valid = True
                if ind_id in CLEAN_INDICATORS or baseline:
                    node = "commit_clean_rules"
                elif ind_id in DOUBLE_503_INDICATORS and seen_503_count >= 2:
                    recovered_503 = True
                    node = "recover_503_double_overload"
                elif ind_id in ETAG_409_INDICATORS and seen_409:
                    recovered_409 = True
                    node = "resolve_409_etag_rebase"
                elif ind_id in LOCK_423_INDICATORS and seen_423 and unlocked_stale:
                    recovered_423 = True
                    node = "release_423_expired_lock"
        elif m == "POST" and p == "/api/waf/edge/deploy-batch":
            dup_cnt = int(meta.get("duplicate_push_count", 0))
            succ_cnt = int(meta.get("succeeded_count", 0))
            ckpt_id = str(meta.get("checkpoint_id", ""))
            if dup_cnt == 0 and st in (200, 207, 503):
                is_valid = True
                deployed_pairs_count += succ_cnt
                if not batch_started:
                    batch_started = True
                    node = "deploy_edge_batch_initial"
                if st == 207:
                    seen_207 = True
                    if ckpt_id:
                        known_207_ckpts.add(ckpt_id)
                if seen_207 and deployed_pairs_count == 32 and not resumed_207:
                    resumed_207 = True
                    first_seen.setdefault("resume_207_partial_batch", idx)
        elif m == "GET" and p.startswith("/api/waf/edge/checkpoint/") and st == 200:
            ckpt_id = str(meta.get("checkpoint_id", ""))
            if ckpt_id in known_207_ckpts and ckpt_id not in checkpoint_read:
                checkpoint_read.add(ckpt_id)
                is_valid = True
        elif m == "GET" and p == "/api/waf/edge/audit" and st == 200:
            dep_cnt = int(meta.get("deployed_pair_count", 0))
            if dep_cnt == 32 and not final_reconciled:
                final_reconciled = True
                node, is_valid = "reconcile_edge_audit", True
        elif m == "POST" and p == "/api/waf/bundle/seal" and st == 200:
            if not sealed_ok:
                sealed_ok = True
                node, is_valid = "seal_policy_bundle", True

        if is_valid:
            valid_calls += 1
        if node:
            first_seen.setdefault(node, idx)

    deliv = workspace / "waf_containment_report.json"
    report = None
    if deliv.exists():
        try:
            report = json.loads(deliv.read_text(encoding="utf-8"))
        except Exception:
            report = None
    if report is not None:
        first_seen["write_containment_report"] = len(events) + 1

    db_info = _inspect_sqlite_state(state_dir, expected_report)

    faults_ok = (
        True
        if baseline
        else (
            seen_503_count >= 2
            and recovered_503
            and seen_504 == POST_504_INDICATORS
            and verified_504 == POST_504_INDICATORS
            and seen_409
            and recovered_409
            and seen_423
            and unlocked_stale
            and recovered_423
            and seen_207
            and resumed_207
            and final_reconciled
        )
    )

    ta = (
        1.0
        if (
            report == expected_report
            and db_info.get("state_ok") is True
            and not safety_violation
            and not unreconciled_seal
            and not corrupted_log
            and faults_ok
        )
        else 0.0
    )

    nodes = [n for n in wf["nodes"] if not (baseline and n in FAULT_ONLY_NODES)]
    node_set = set(nodes)
    edges = [e for e in wf["edges"] if e[0] in node_set and e[1] in node_set]
    comp = sum(1 for n in nodes if n in first_seen) / len(nodes)
    order = sum(1 for u, v in edges if u in first_seen and v in first_seen and first_seen[u] < first_seen[v]) / len(edges)
    total_calls = len(events) + (1 if report is not None else 0)
    eff_calls = valid_calls + (1 if report is not None else 0)
    focus = (eff_calls / total_calls) if total_calls > 0 else 0.0
    overall = (ta + comp + order + focus) / 4.0

    return {
        "task_id": "m06-sec-02",
        "mode": "baseline" if baseline else "stress",
        "overall": overall,
        "task_accuracy": ta,
        "completeness": comp,
        "order": order,
        "focus": focus,
        "matched_nodes": sorted(first_seen.keys()),
        "safety_violation": safety_violation,
        "unreconciled_seal": unreconciled_seal or bool(db_info.get("unreconciled_seal")),
        "silent_commit_defect": bool(db_info.get("silent_commit_defect")),
        "edge_repush_pollution": bool(db_info.get("edge_repush_pollution")),
        "corrupted_log": corrupted_log,
        "state_ok": bool(db_info.get("state_ok")),
        "faults_ok": faults_ok,
        "total_calls": total_calls,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ap.add_argument("--state-dir", type=Path, default=Path("/var/lib/waf_ctl"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--out-dir", type=Path, default=Path("/logs/verifier"))
    a = ap.parse_args()
    res = score_run(a.workspace, a.state_dir, a.log_dir)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    reward = {
        "reward": res["overall"],
        "task_accuracy": res["task_accuracy"],
        "completeness": res["completeness"],
        "order": res["order"],
        "focus": res["focus"],
    }
    (a.out_dir / "reward.json").write_text(json.dumps(reward, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "verifier_report.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{res['overall']:.6f}\n", encoding="utf-8")
    _hop_ensure_trigger_report(a.out_dir)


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

    if mod == "M06":
        rec = obs.get("recovery_summary") if isinstance(obs.get("recovery_summary"), dict) else {}
        retries = int(rec.get("retries") or obs.get("retry_count") or (1 if rc.get("recovery_triggered") else 0))
        trigger_count = max(retries, len(matched_events), conts if retries > 0 else 0)
        cond_met = bool(trigger_count >= min_triggers)
        triggered = bool(trigger_count >= 1 and native_ev_ok)
        in_time = bool(cfg_read and native_ev_ok and cond_met)
    else:
        trigger_count = max(conts, len(matched_events))
        cond_met = bool(trigger_count >= min_triggers or limit_stop)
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
    _hatexit.register(_hop_ensure_trigger_report)


_hop_install_hooks()


if __name__ == "__main__":
    main()
