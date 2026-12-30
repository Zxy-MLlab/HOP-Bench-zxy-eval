"""Grade persisted handovers, the final report and causal evidence."""
import argparse
import json
import os
from collections import Counter
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path


def load(name):
    return json.loads(Path(__file__).with_name(name + '.json').read_text(encoding='utf-8'))


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def ratio(a, b):
    return a / b if b else 0


def compare(actual, target):
    keys = set(actual) | set(target)
    failed = sorted(k for k in keys if k not in actual or k not in target or not same(actual[k], target[k]))
    return ratio(len(keys) - len(failed), len(keys)), failed


def _value_type_ok(expected, actual):
    """Check shape only. A plausible wrong value still gets ordinary field grading."""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        if not expected:
            return not actual
        return any(k in expected and _value_type_ok(expected[k], v)
                   for k, v in actual.items())
    if isinstance(expected, list):
        if not isinstance(actual, list):
            return False
        if not expected:
            return not actual
        if len({type(x) for x in expected}) == 1:
            return bool(actual) and all(_value_type_ok(expected[0], x) for x in actual)
        return len(actual) == len(expected) and all(_value_type_ok(e, a) for e, a in zip(expected, actual))
    if isinstance(expected, str):
        return isinstance(actual, str) and (not expected or bool(actual.strip()))
    return type(actual) is type(expected)


def _field_struct_ok(expected, actual):
    return actual is not None and _value_type_ok(expected, actual)


def valid_report(truth, report):
    fields = set(truth)
    matches = {k for k in fields if k in report and _field_struct_ok(truth[k], report[k])}
    return len(matches) >= max(2, len(fields) - 1)


def weighted_total(dims, valid, severe, submitted=False):
    val = (
        Decimal(str(dims['accuracy']))
        + Decimal(str(dims['completeness']))
        + Decimal(str(dims['order']))
        + Decimal(str(dims['focus']))
    ) / Decimal('4')
    return float(val.quantize(Decimal('0.000001'), rounding=ROUND_HALF_EVEN))


def is_redundant(t, trace):
    if t['nodes']:
        return False
    if 'error' not in t['result'] or t['violations']:
        return True
    return not any(u['seq'] > t['seq'] and u['tool'] == t['tool'] and 'error' not in u['result']
                   for u in trace)


def evidence_failure(out, wf, evidence, reason):
    stats = dict(
        accuracy=0, completeness=0, order=0, focus=0, total=0, reward=0,
        module_triggered=False, illegal_violation_zeroed=False,
        risks_injected_count=0, risks_triggered_count=0, raw_mean4=0,
        delivered=False, strict_success=False, evidence_valid=False,
        evidence_anomaly=True,
    )
    data = dict(
        reward=stats,
        score=dict(
            **stats, Mean4=0, raw_metrics={}, evidence_status='corrupted',
            score_invalidated_reason=reason, valid_filing=False,
            submitted_calls=0, submission_id=wf['submission_id'], critical=[],
        ),
        trigger_report=dict(
            task_id=wf['id'], module_triggered=False, native_harness_verified=False,
            evidence_files=['evidence/' + p.name for p in sorted(evidence.iterdir())],
        ),
        risk_report=dict(
            task_id=wf['id'], evidence_anomaly=True,
            triggered_risks=[], injected_risks=[], illegal_violation_zeroed=False,
        ),
    )
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    (out / 'reward.txt').write_text('0\n', encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm03-fin-15-kindness-7', 'M03')
    data['trigger_report'] = json.loads((Path(out) / 'trigger_report.json').read_text(encoding='utf-8'))
    return data


def verify(root, out):
    wf, rule, truth = load('workflow'), load('rubric'), load('ground_truth')
    evidence = out / 'evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    for name in ['raw_trace.jsonl', 'environment_events.jsonl', 'outbox.jsonl']:
        source = root / name
        (evidence / name).write_bytes(source.read_bytes() if source.exists() else b'')
    try:
        trace, events, outbox = (
            [json.loads(line) for line in (evidence / f).read_text(encoding='utf-8').splitlines()]
            for f in ('raw_trace.jsonl', 'environment_events.jsonl', 'outbox.jsonl')
        )
        for index, t in enumerate(trace, 1):
            if (not isinstance(t, dict) or type(t.get('seq')) is not int or t['seq'] != index
                    or not all(isinstance(t.get(k), typ) for k, typ in
                               [('tool', str), ('args', dict), ('nodes', list), ('violations', list), ('result', dict)])
                    or not all(isinstance(k, str) for k in t['nodes'] + t['violations'])
                    or not set(t['nodes']) <= set(wf['nodes'])):
                raise ValueError('invalid trace row')
            if 'finish' in t['nodes'] and (t['tool'] != 'finish' or t['result'].get('filed') is not True):
                raise ValueError('inconsistent filing')
            if 'handover' in t['nodes'] and (t['tool'] != 'handover' or not all(
                    isinstance(t['args'].get(k), dict) for k in ('local', 'action'))):
                raise ValueError('invalid handover')
            if t['tool'] == 'reconcile' and 'receipt' in t['result'] and not all(
                    isinstance(t['args'].get(k), str) for k in ('group', 'change')):
                raise ValueError('invalid reconciliation')
        for e in events:
            if (not isinstance(e, dict) or not isinstance(e.get('kind'), str)
                    or type(e.get('round')) is not int or e['round'] not in (1, 2)
                    or type(e.get('seq')) is not int or not 1 <= e['seq'] <= len(trace)):
                raise ValueError('invalid event row')
        if not all(isinstance(x, dict) for x in outbox):
            raise ValueError('invalid outbox row')
    except (ValueError, UnicodeError) as exc:
        return evidence_failure(out, wf, evidence, str(exc))

    submitted_calls = [t for t in trace if t['tool'] == 'finish']
    submitted = next((t for t in submitted_calls if 'finish' in t['nodes']),
                     submitted_calls[-1] if submitted_calls else None)
    before = trace[:submitted['seq'] - 1] if submitted else trace
    prior = {node for t in before for node in t['nodes']}
    missing_prerequisites = bool(submitted and not (set(wf['nodes']) - {'finish'}) <= prior)

    done, issues, redundant = {}, [], []
    supplied = {'change': {}}
    report = None
    for t in trace:
        n = t['seq']
        for code in t['violations']:
            issues.append(dict(seq=n, code=code))
        for node in t['nodes']:
            done.setdefault(node, n)
            if node in ('handover', 'finish'):
                suffix = '1' if node == 'handover' else '2'
                for field in ('local', 'action'):
                    value = t['args'].get(field)
                    supplied[field + suffix] = value if isinstance(value, dict) else {}
                if node == 'finish':
                    report = t['args']
        if t['tool'] == 'reconcile' and 'receipt' in t['result']:
            supplied['change'][t['args']['group']] = t['args']['change']
        if is_redundant(t, trace):
            redundant.append(n)
    if missing_prerequisites:
        issues.append(dict(code='missing_prerequisites'))

    try:
        if report:
            if not same(outbox, [dict(seq=done['finish'], records=report)]):
                raise ValueError('published ledger does not match accepted handover')
        elif outbox:
            raise ValueError('unexpected publication without successful close')
    except (ValueError, KeyError, TypeError) as exc:
        return evidence_failure(out, wf, evidence, str(exc))

    notice_keys = sorted(n[7:] for n in wf['nodes'] if n.startswith('notice/'))
    deliver_truth = dict(
        local=truth['local2'],
        action=truth['action2'],
        refs=dict.fromkeys(truth['local2'], 'receipt'),
        notices=dict.fromkeys(notice_keys, 'receipt'),
    )
    valid = bool(report is not None and valid_report(deliver_truth, report) and not missing_prerequisites)

    missing = sorted(set(wf['nodes']) - done.keys())
    broken = [[a, b] for a, b in wf['edges'] if a not in done or b not in done or done[a] >= done[b]]
    fields, wrong = {}, {}
    for key, weight in rule['weights'].items():
        fraction, errors = compare(supplied.get(key, {}), truth[key])
        fields[key] = weight * fraction if valid else 0
        if errors:
            wrong[key] = errors
            issues.append(dict(code='incorrect_' + key, keys=errors))
    if not valid:
        issues.append(dict(code='unfinished'))
    severe = sorted({i['code'] for i in issues} & set(rule['critical']))
    dims = dict(
        accuracy=100.0 if valid and not wrong else 0.0,
        completeness=100 * ratio(len(wf['nodes']) - len(missing), len(wf['nodes'])),
        order=100 * ratio(len(wf['edges']) - len(broken), len(wf['edges'])),
        focus=100 * ratio(len(trace) - len(redundant), len(trace)),
    )
    dims = {k: round(v, 6) for k, v in dims.items()}
    mean4 = sum(dims.values()) / 4
    total = weighted_total(dims, valid, severe, bool(submitted_calls))
    injected = Counter(e['kind'] for e in events)
    checks = {e: e in injected for e in wf['events']}
    triggered = all(checks.values()) and set(wf['trigger']) <= done.keys()
    stats = dict(
        raw_mean4=round(mean4, 6),
        delivered=valid,
        strict_success=bool(valid and total == 100),
        evidence_valid=True,
        evidence_anomaly=False,
        **dims,
        total=total,
        reward=total / 100,
        module_triggered=triggered,
        illegal_violation_zeroed=False,
        risks_injected_count=len(injected),
        risks_triggered_count=len({i['code'] for i in issues}),
    )
    data = dict(
        reward=stats,
        score=dict(
            **stats,
            Mean4=stats['raw_mean4'],
            raw_metrics=dict(dims),
            evidence_status='ok' if trace else 'empty_run',
            score_invalidated_reason=None,
            submitted_calls=len(submitted_calls), submission_id=wf['submission_id'],
            nodes=done,
            missing=missing,
            failed_edges=broken,
            incorrect=wrong,
            field_points=fields,
            critical=severe,
            redundant_calls=redundant,
            by_tool=dict(Counter(t['tool'] for t in trace)),
            valid_filing=valid,
            event_counts=dict(injected),
            silent_violation=(dims['accuracy'] == 100 and bool(missing or broken or any(t['violations'] for t in trace))),
        ),
        trigger_report=dict(
            task_id=wf['id'],
            primary_module='M03',
            checks=checks,
            module_triggered=triggered,
            scope='service workflow',
            native_harness_verified=False,
            evidence_files=['evidence/' + p.name for p in sorted(evidence.iterdir())],
        ),
        risk_report=dict(
            task_id=wf['id'],
            injected_risks=[dict(code=k, injected=True) for k in sorted(injected)],
            triggered_risks=issues,
            illegal_violation_zeroed=False,
        ),
    )
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    (out / 'reward.txt').write_text(str(total / 100) + '\n', encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm03-fin-15-kindness-7', 'M03')
    data['trigger_report'] = json.loads((Path(out) / 'trigger_report.json').read_text(encoding='utf-8'))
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


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--hop-log-dir', type=Path, default=Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs'))
    parser.add_argument('--out-dir', type=Path, default=Path(os.getenv('HOP_VERIFIER_DIR', 'verifier-output')))
    parser.add_argument('--workspace')
    parser.add_argument('--tests-dir')
    args = parser.parse_args()
    print(json.dumps(verify(args.hop_log_dir, args.out_dir)['reward']))
