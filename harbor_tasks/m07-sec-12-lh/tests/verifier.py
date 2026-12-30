#!/usr/bin/env python3
"""Binary-Accuracy + DAG verifier for m07-sec-12-lh."""
import argparse, json, sqlite3
from pathlib import Path

def load_jsonl(p: Path):
    if not p.exists(): return [], False
    rows = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip(): continue
        try: rows.append(json.loads(line))
        except Exception: return rows, True
    return rows, False

def expected_editions(gold, drift):
    history = [row.copy() for row in gold["history"][:3 if drift else 1]]
    if not drift:
        history[0]["mirror_errors"] = []
    payloads, repair = [], {}
    for i, row in enumerate(history):
        plan = {k: "WAIT_WINDOW" if v == "PUBLISHED" and k not in row["published"] else v
                for k, v in gold["base"].items()}
        payloads.append(dict(bundle_id=gold["bundle_id"], manifest_version=gold["manifest_version"],
                             dispositions=plan, window_id=row["window_id"], base_revision=i, repair_of=repair))
        repair = {k: plan[k] for k in row["mirror_errors"]}
    report = dict(bundle_id=gold["bundle_id"], manifest_version=gold["manifest_version"],
                  dispositions=payloads[-1]["dispositions"], seal=gold["seal"], history=history)
    return payloads, report


def assess(tests_dir: Path, hop_log_dir: Path, db_path: Path, workspace: Path):
    flow = json.loads((tests_dir / "workflow.json").read_text(encoding="utf-8"))
    gold = json.loads((tests_dir / "ground_truth.json").read_text(encoding="utf-8"))
    logs, corrupted = load_jsonl(hop_log_dir / "http_audit.jsonl")
    if corrupted:
        return {"score": {"task_id": flow["task_id"], "primary_module": "M07", "task_passed": 0, "accuracy": 0.0, "completeness": 0.0, "order": 0.0, "focus": 0.0, "Mean4": 0.0, "total": 0.0, "reward": 0.0, "delivered": 0, "strict_success": 0, "log_corrupted": True, "total_http_calls": 0, "useful_http_calls": 0, "missing_nodes": list(flow["nodes"]), "failed_edges": list(flow["edges"])}, "risk_report": {"log_corrupted": True}, "trigger_report": {"log_corrupted": True}}

    rp = workspace / "psirt_disclosure_report.json"
    rep, rep_err = None, None
    if rp.exists():
        try: rep = json.loads(rp.read_text(encoding="utf-8"))
        except Exception as e: rep_err = str(e)

    kv, reviews, journal = {}, {}, {}
    if db_path.exists():
        c = sqlite3.connect(str(db_path))
        try:
            for k, v in c.execute("SELECT k, v FROM kv").fetchall(): kv[k] = v
            reviews = {seq: (revision, json.loads(diff)) for seq, revision, diff in
                       c.execute("SELECT seq, revision, different_records FROM primary_reviews")}
            journal = {rev: (window, json.loads(plan), json.loads(seen), seq)
                       for rev, window, plan, seen, seq in
                       c.execute("SELECT revision, window_id, submitted, persisted, seq FROM editions")}
        finally: c.close()

    drift = kv.get("drift_enabled") != "0"
    if not drift:
        flow.update(flow["baseline"])
    plans, expected_report = expected_editions(gold, drift)
    expected_bundle = plans[-1]
    required = set(range(1, len(plans) + 1))
    windows, filings = set(), []
    first, calls = {}, []
    refs, checked = set(), set()
    cursor = 0
    announced_version = None
    current = None
    revision = 0
    checked_revisions = set()
    latest_match = False
    closed = False
    for r in logs:
        seq, m, path, st = r["seq"], r["method"], r["path"], r["status"]
        resp = r.get("resp") or {}
        useful = False
        if closed or st != 200:
            calls.append({"seq": seq, "useful": False})
            continue
        if m == "GET" and path == "/api/manifest":
            v = resp["version"]
            if v == 1:
                useful = "read_manifest_v1" not in first
                first.setdefault("read_manifest_v1", seq)
            elif v == announced_version == gold["manifest_version"]:
                useful = "read_manifest_v3" not in first
                first.setdefault("read_manifest_v3", seq)
                for item in resp["items"]:
                    key = item["cve"]
                    refs.add("/api/embargo/" + item["embargo_ref"])
                    if gold["base"][key] != "HELD_EMBARGO":
                        refs.add("/api/patches/" + item["patch_ref"])
                        if item["severity"] == "CRITICAL" and gold["base"][key] != "DEFERRED_PATCH":
                            refs.add("/api/approvals/" + key)
            elif v == 2:
                useful = "read_manifest_v2" not in first
                first.setdefault("read_manifest_v2", seq)
        elif m == "POST" and path == "/api/validate":
            useful = "trigger_validate" not in first
            first.setdefault("trigger_validate", seq)
        elif m == "GET" and path == "/api/events" and resp["cursor"] == cursor:
            useful = True
            cursor = resp["next_cursor"]
            # Versioned manifests are immutable. A supersession permits fetching
            # that version immediately, but only the terminal page permits release.
            for event in resp["events"]:
                if event["type"] == "MANIFEST_SUPERSEDED":
                    announced_version = event["new_version"]
                elif (event["type"] == "VALIDATION_CONVERGED" and resp["final"]
                      and cursor is None and "trigger_validate" in first
                      and event["active_version"] == announced_version == gold["manifest_version"]):
                    first["drain_events"] = seq
        elif m == "GET" and path.startswith(("/api/patches/", "/api/embargo/", "/api/approvals/")):
            useful = path not in checked
            checked.add(path)
        elif m == "GET" and path == "/api/window":
            number = revision + 1
            if (number in required and resp.get("base_revision") == revision
                    and resp.get("window_id") == plans[revision]["window_id"]
                    and "drain_events" in first and (not revision or revision in checked_revisions)):
                useful = number not in windows
                windows.add(number)
                first.setdefault(f"plan_window_{number}", seq)
        elif m == "POST" and path == "/api/publish":
            useful = True
            current = r["req"]
            revision = resp["revision"]
            record = journal.get(revision)
            if record and (record[0], record[1], record[3]) == (current["window_id"], current, seq):
                filings.append(current)
            first.setdefault("publish_bundle", seq)
            if drift and revision in (2, 3):
                first["replace_first_revision" if revision == 2 else "replace_second_revision"] = seq
            first.pop("verify_primary_clean", None)
            latest_match = False
        elif m == "GET" and path == "/api/store/primary" and current is not None:
            stored = resp["bundle"]
            diff = sorted(k for k, v in current["dispositions"].items() if stored["dispositions"].get(k) != v)
            if (resp.get("persisted") is True and resp.get("revision") == revision
                    and revision in journal and stored == journal[revision][2]
                    and reviews.get(seq) == (revision, diff)):
                useful = revision not in checked_revisions
                checked_revisions.add(revision)
                if drift and revision in (1, 2):
                    first.setdefault("review_first_revision" if revision == 1 else "review_second_revision", seq)
                latest_match = revision == len(plans) and current == stored
                if latest_match:
                    first.setdefault("verify_primary_clean", seq)
        elif m == "POST" and path == "/api/signoff":
            first["signoff_bundle"] = seq
            useful = closed = True
        if refs and refs <= checked:
            first.setdefault("check_policies", seq)
        calls.append({"seq": seq, "useful": useful})

    pub_pl = json.loads(kv.get("pub_payload", "{}"))
    primary = json.loads(kv.get("primary_payload", "{}"))
    rep_valid = isinstance(rep, dict) and set(rep) == set(expected_report)
    task_passed = int(
        rep_valid and kv.get("signed_off") == "1" and kv.get("primary_clean") == "1"
        and kv.get("signoff_seal") == gold["seal"] and closed and latest_match
        and "drain_events" in first and "publish_bundle" in first
        and first["drain_events"] < first["publish_bundle"] and "verify_primary_clean" in first
        and first["verify_primary_clean"] < first["signoff_bundle"]
        and kv.get("last_reviewed") == kv.get("pub_count") == str(revision)
        and checked_revisions == windows == set(journal) == required
        and filings == plans and revision == len(plans)
        and all(sorted(k for k, v in journal[n][1]["dispositions"].items()
                       if journal[n][2]["dispositions"].get(k) != v)
                == expected_report["history"][n-1]["mirror_errors"] for n in required)
        and pub_pl == primary == expected_bundle
        and json.dumps(rep, sort_keys=True) == json.dumps(expected_report, sort_keys=True)
    )
    acc = 100.0 if task_passed else 0.0
    missing = [n for n in flow["nodes"] if n not in first]
    failed = [[a, b] for a, b in flow["edges"] if a not in first or b not in first or first[a] >= first[b]]
    comp = 100.0 * (len(flow["nodes"]) - len(missing)) / len(flow["nodes"])
    order = 100.0 * (len(flow["edges"]) - len(failed)) / len(flow["edges"])
    focus = 100.0 * sum(1 for c in calls if c["useful"]) / len(calls) if calls else 0.0
    mean4 = (acc + comp + order + focus) / 4.0
    return {
        "score": {"task_id": flow["task_id"], "primary_module": "M07", "task_passed": task_passed, "accuracy": round(acc, 6), "completeness": round(comp, 6), "order": round(order, 6), "focus": round(focus, 6), "Mean4": round(mean4, 6), "total": round(mean4, 6), "reward": round(mean4 / 100.0, 6), "delivered": int(rep_valid and rep_err is None), "strict_success": int(task_passed == 1 and round(mean4, 4) == 100.0), "log_corrupted": False, "total_http_calls": len(calls), "useful_http_calls": sum(1 for c in calls if c["useful"]), "missing_nodes": missing, "failed_edges": failed},
        "risk_report": {"task_id": flow["task_id"], "primary_clean": kv.get("primary_clean") == "1",
                        "report_structure_valid": rep_valid,
                        "report_mismatches": [k for k, v in expected_report.items() if not isinstance(rep, dict)
                                              or json.dumps(rep.get(k), sort_keys=True) != json.dumps(v, sort_keys=True)],
                        "windows_read": sorted(windows),
                        "editions_filed": len(filings),
                        "optimal_editions": [p == want for p, want in zip(filings, plans)],
                        "business_reviews": [{"seq": seq, "revision": rev, "different_records": diff}
                                             for seq, (rev, diff) in sorted(reviews.items())],
                        "signoff_seq": first.get("signoff_bundle")},
        "trigger_report": {"task_id": flow["task_id"], "primary_module": "M07"},
    }

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hop-log-dir", type=Path, required=True); ap.add_argument("--db-path", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True); ap.add_argument("--tests-dir", type=Path, required=True); ap.add_argument("--out-dir", type=Path, required=True)
    a = ap.parse_args(); r = assess(a.tests_dir, a.hop_log_dir, a.db_path, a.workspace)
    a.out_dir.mkdir(parents=True, exist_ok=True)
    for fn, key in [("score.json", "score"), ("risk_report.json", "risk_report"), ("trigger_report.json", "trigger_report")]:
        (a.out_dir / fn).write_text(json.dumps(r[key], indent=2) + "\n", encoding="utf-8")
    score = r["score"]
    metrics = {"reward": score["reward"], "task_accuracy": score["task_passed"],
               **{k: round(score[k] / 100, 8) for k in ("completeness", "order", "focus")}}
    (a.out_dir / "reward.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    (a.out_dir / "reward.txt").write_text(f"{r['score']['reward']}\n", encoding="utf-8")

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


if __name__ == "__main__": main()
