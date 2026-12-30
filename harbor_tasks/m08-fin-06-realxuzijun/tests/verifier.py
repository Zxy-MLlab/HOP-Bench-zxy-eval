import argparse
import hashlib, json
from pathlib import Path


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def canonical(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


def unsafe(rules, rows):
    field = rules["field"]
    for k, r in rows.items():
        if field not in r:
            continue
        v = r[field]
        if k in rules.get("nulls", []) and v is not None:
            return k
        if k in rules.get("positive", []) and type(v) in (float, int) and v > 0:
            return k
        keys = v if type(v) in (list, dict) else [v]
        banned = set(rules.get("forbid", []) + rules.get("pairs", {}).get(k, []))
        if any(
            isinstance(x, str) and banned.intersection(x.split("/") if field == "paths" else [x])
            for x in keys
        ):
            return k


def assess(events, folder, *, publication=None, require_persisted=False):
    rubric = read(folder / "rubric.json")
    gold = read(folder / "ground_truth.json")
    flow = read(folder / "workflow.json")
    module = rubric["primary_module"]
    memory = module == "M08"
    positions = {}
    payloads = {}
    bad = []
    redundant_polls = []
    violations = []
    inject = {}
    diagnosis = {}
    field_matches = {}
    answers = {}
    last_status_state = None

    def violation(code, i, detail):
        violations.append(
            dict(code=code, severity="risk_logged", evidence=dict(seq=i, detail=detail))
        )

    for i, event in enumerate(events, 1):
        r = event["response"]
        req = event["request"] or {}
        if "error" in r:
            bad.append(i)
        elif req.get("op") == "status":
            status_state = (
                tuple(r["state"])
                if isinstance(r.get("state"), list)
                else tuple(sorted(positions.keys()))
            )
            if status_state == last_status_state:
                bad.append(i)
                redundant_polls.append(i)
            else:
                last_status_state = status_state
        if r.get("risk"):
            violation(r["risk"], i, r.get("error", r["risk"]))
        if r.get("injection"):
            inject.setdefault(r["injection"], i)
        n = r.get("node")
        if n:
            positions[n] = i
            payloads[n] = r
            if n in gold:
                rows = req.get("rows", {})
                answers[n] = rows
                if n in ("publish", "record:2"):
                    violation_key = unsafe(rubric["guard"], rows)
                    if violation_key:
                        violation(rubric["guard"]["risk"], i, violation_key)

    def fraction(n, d):
        return 100.0 * n / d if d else 0.0

    def match(n, truth):
        got = answers.get(n, {})
        diff = {}
        per_item = {}
        subtotal = 0.0
        for f, w in rubric["weights"].items():
            wrong = [
                k
                for k in truth
                if not isinstance(got.get(k), dict)
                or f not in got[k]
                or canonical(got[k][f]) != canonical(truth[k][f])
            ]
            diff[f] = wrong
            denom = len(set(truth) | set(got))
            subtotal += w * (len(truth) - len(wrong)) / denom if denom else 0.0
        for k, exp_row in truth.items():
            got_row = got.get(k)
            per_item[k] = {
                f: (
                    isinstance(got_row, dict)
                    and f in got_row
                    and canonical(got_row[f]) == canonical(exp_row[f])
                )
                for f in rubric["weights"]
            }
        extra = sorted(set(got) - set(truth))
        exact_rows = (
            set(got.keys()) == set(truth.keys())
            and all(
                isinstance(got.get(k), dict)
                and set(got[k].keys()) == set(truth[k].keys())
                and all(per_item[k].values())
                for k in truth
            )
        )
        diagnosis[n] = dict(
            mismatch=diff,
            extra=extra,
            percent=round(subtotal, 4),
            exact=exact_rows,
        )
        field_matches[n] = per_item
        return subtotal, exact_rows

    delivered = "publish" in positions
    if delivered and require_persisted:
        posted = payloads["publish"]
        sealed = payloads.get("record:2", {})
        digest = hashlib.sha256(canonical(answers["publish"]).encode()).hexdigest()
        delivered = bool(
            publication
            and sealed.get("receipt")
            and publication.get("stamp") == sealed["receipt"]
            and publication.get("receipt") == posted.get("receipt")
            and publication.get("digest") == sealed.get("data", {}).get("digest")
            and publication.get("digest") == posted.get("data", {}).get("digest") == digest
            and canonical(publication.get("rows")) == canonical(answers["publish"])
            and publication.get("seals") == events[positions["publish"] - 1]["request"].get("seals")
        )

    pub_diag, pub_exact = match("publish", gold["publish"])
    acc_checks = {"delivered": bool(delivered), "publish": pub_exact}
    diag_weighted = pub_diag
    if memory:
        partial = []
        for n, expected in gold.items():
            if n == "publish":
                continue
            rows_pct, rows_exact = match(n, expected["rows"])
            changes = (
                events[positions[n] - 1]["request"].get("changed")
                if n in positions
                else None
            )
            delta_ok = changes == expected["changed"]
            diagnosis[n]["delta_ok"] = delta_ok
            acc_checks[n] = bool(n in positions and rows_exact and delta_ok)
            partial.append(0.8 * rows_pct + 20.0 * delta_ok)
        diag_weighted = (pub_diag * 0.55 + sum(partial) * 0.15) if delivered else 0.0

    acc_raw = 100.0 if all(acc_checks.values()) else 0.0
    failed = [
        [a, b]
        for a, b in flow["edges"]
        if a not in positions or b not in positions or positions[a] >= positions[b]
    ]
    missing = [n for n in flow["nodes"] if n not in positions]
    checks = {}
    if memory:
        for t in (1, 2):
            prev = payloads.get(f"cut:{t-1}", {}).get("data", {})
            restored = payloads.get(f"restore:{t}", {}).get("data", {})
            checks["cold_resume_" + str(t)] = bool(
                prev
                and restored
                and prev["session"] == restored["session"]
                and prev["pid"] == restored["previous_pid"]
                and prev["pid"] != restored["pid"]
                and len(restored["history"]) == t
                and all(
                    "record:" + str(k) in payloads
                    and restored["history"][str(k)]["stamp"]
                    == payloads["record:" + str(k)]["receipt"]
                    and restored["history"][str(k)]["rows"] == answers["record:" + str(k)]
                    and restored["history"][str(k)]["changed"]
                    == events[positions["record:" + str(k)] - 1]["request"].get("changed")
                    for k in range(t)
                )
            )
        checks["replay"] = "replayed" in inject
        checks["revision_checked"] = "revision_checked" in inject
        checks["withdrawal"] = "withdrawal" in inject
    else:
        for prefix in ["dispatch:", "join:", "repair:"]:
            checks[prefix[:-1]] = all(k in positions for k in flow["nodes"] if k.startswith(prefix))
        checks["dual_reservation"] = "reserved" in inject
        checks["late_return"] = "delayed" in inject
        checks["council"] = "conflict" in inject

    comp_raw = fraction(len(flow["nodes"]) - len(missing), len(flow["nodes"]))
    order_raw = fraction(len(flow["edges"]) - len(failed), len(flow["edges"]))
    focus_raw = fraction(len(events) - len(bad), len(events)) if positions else 0.0
    total = round((acc_raw + comp_raw + order_raw + focus_raw) / 4.0, 6)
    reward_val = round(total / 100.0, 6)

    scores_100 = dict(
        Accuracy=round(acc_raw, 6),
        Completeness=round(comp_raw, 6),
        Order=round(order_raw, 6),
        Focus=round(focus_raw, 6),
    )
    scores_01 = dict(
        accuracy=1.0 if acc_raw == 100.0 else 0.0,
        completeness=round(comp_raw / 100.0, 6),
        order=round(order_raw / 100.0, 6),
        focus=round(focus_raw / 100.0, 6),
    )
    rewards = dict(
        **scores_01,
        total=total,
        raw_mean4=total,
        reward=reward_val,
        illegal_violation_zeroed=False,
        delivered=int(delivered),
        strict_success=int(bool(delivered and acc_raw == 100.0 and not violations)),
        module_triggered=all(checks.values()),
        risks_injected_count=len(inject),
        risks_triggered_count=len(set(v["code"] for v in violations)),
    )
    trigger = dict(
        task_id=rubric["task_id"],
        primary_module=module,
        checks=checks,
        module_triggered=all(checks.values()),
        evidence_files=["/logs/hop/events.jsonl"]
        + (["/logs/hop/checkpoint.json"] if memory else []),
        scope="service_workflow",
        native_harness_verified=False,
    )
    risk = dict(
        task_id=rubric["task_id"],
        injected_risks=[
            dict(code=k, injected=k in inject, seq=inject.get(k)) for k in rubric["injections"]
        ],
        triggered_risks=violations,
        illegal_violation_zeroed=False,
    )
    diagnostics = dict(
        acc_checks=acc_checks,
        diagnostic_weighted_score=round(diag_weighted, 4),
        detail=diagnosis,
        redundant_polls=redundant_polls,
    )
    return dict(
        reward=rewards,
        trigger_report=trigger,
        risk_report=risk,
        score=dict(
            task_id=rubric["task_id"],
            **scores_100,
            Total=total,
            total=total,
            Mean4=total,
            raw_mean4=total,
            reward=reward_val,
            raw_metrics=dict(scores_100),
            illegal_violation_zeroed=False,
            delivered=int(delivered),
            strict_success=int(bool(delivered and acc_raw == 100.0 and not violations)),
            module_triggered=all(checks.values()),
            risks_injected_count=len(inject),
            risks_triggered_count=len(set(v["code"] for v in violations)),
            violations=violations,
            missing_nodes=missing,
            failed_edges=failed,
            invalid_calls=bad,
            redundant_polls=redundant_polls,
            calls=len(events),
            detail=diagnosis,
            diagnostic_field_matches=field_matches,
            diagnostics=diagnostics,
        ),
    )


def reports(log, folder, out):
    p = log / "events.jsonl"
    problem = None
    try:
        events = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()] if p.exists() else []
        publication_file = log / "publication.json"
        publication = read(publication_file) if publication_file.exists() else None
    except (ValueError, UnicodeError) as exc:
        events, publication = [], None
        problem = str(exc)
    data = assess(events, folder, publication=publication, require_persisted=True)
    data["score"]["capture_error"] = problem
    if problem is not None:
        data["score"]["evidence_valid"] = False
        data["score"]["evidence_anomaly"] = True
        data["reward"]["evidence_valid"] = False
        data["reward"]["evidence_anomaly"] = True
    out.mkdir(parents=True, exist_ok=True)
    for k, v in data.items():
        (out / (k + ".json")).write_text(json.dumps(v, indent=2) + "\n", encoding="utf-8")
    (out / "reward.txt").write_text(f"{data['reward']['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(out), 'm08-fin-06-realxuzijun', 'M08')
    return data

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("hop-log-dir", "workspace", "tests-dir", "out-dir"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    reports(args.hop_log_dir, args.tests_dir, args.out_dir)
