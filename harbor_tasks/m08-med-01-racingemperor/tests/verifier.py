"""Grade the published registry, committed service state and causal evidence."""
import argparse
from decimal import Decimal, ROUND_HALF_EVEN
import json
import os
from collections import Counter
from pathlib import Path


def load(name):
    return json.loads(Path(__file__).with_name(name + '.json').read_text(encoding='utf-8'))


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def ratio(a, b):
    return a / b if b else 0


def compare(actual, target):
    if same(actual, target):
        return 1.0, []
    if isinstance(target, dict) and isinstance(actual, dict):
        keys = set(actual) | set(target)
        failed = sorted(k for k in keys if k not in actual or k not in target or not same(actual[k], target[k]))
        return ratio(len(keys) - len(failed), len(keys)), failed
    if isinstance(target, list) and isinstance(actual, list) and len(actual) == len(target):
        failed = [i for i, (a, b) in enumerate(zip(actual, target)) if not same(a, b)]
        return ratio(len(target) - len(failed), len(target)), failed
    return 0.0, ['*']


def resumed(proof):
    before, after = proof.get('before', {}), proof.get('after', {})
    return bool(
        proof.get('restart_verified') is True and proof.get('restart_after_turn') == 7
        and before.get('pid') and after.get('pid') and before['pid'] != after['pid']
        and before.get('session_id') and before['session_id'] == after.get('session_id')
        and before.get('exit_code') == 0 and after.get('resumed_turn') == 8)


def weighted_total(dims, valid=True, severe=(), submitted=False):
    # Equal-weight four dimensions; risks never zero or cap the score.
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


def emit(out, data):
    for name, obj in data.items():
        (out / (name + '.json')).write_text(json.dumps(obj, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    (out / 'reward.txt').write_text(str(data['reward']['reward']) + '\n', encoding='utf-8')
    _hop_ensure_trigger_report(Path(out), 'm08-med-01-racingemperor', 'M08')
    if "trigger_report" in data and (Path(out)/"trigger_report.json").exists():
        data["trigger_report"] = json.loads((Path(out)/"trigger_report.json").read_text(encoding="utf-8"))
    return data


def evidence_failure(out, wf, reason='corrupted'):
    flags = dict(evidence_valid=False, evidence_anomaly=True)
    stats = dict(**flags, accuracy=0, completeness=0, order=0, focus=0, total=0, reward=0,
                 delivered=False, strict_success=False, raw_mean4=0,
                 module_triggered=False, illegal_violation_zeroed=False,
                 native_harness_verified=False, service_worker_restart_verified=False,
                 task_hook_triggered=False,
                 risks_injected_count=0, risks_triggered_count=0)
    score = dict(**stats, Mean4=0, raw_metrics={}, evidence_status='corrupted',
                 score_invalidated_reason=reason, valid_filing=False, submitted_calls=0,
                 critical=[], incorrect={}, missing=wf['nodes'], field_points={}, nodes={},
                 failed_edges=wf['edges'], redundant_calls=[], by_tool={}, event_counts={},
                 submission_id=wf['submission_id'])
    evidence = out / 'evidence'
    ev_files = ['evidence/' + p.name for p in sorted(evidence.iterdir())] if evidence.exists() else []
    return emit(out, dict(reward=stats, score=score,
        trigger_report=dict(**flags, evidence_status='corrupted', task_id=wf['id'], primary_module='M08',
                            module_triggered=False, native_harness_verified=False,
                            service_worker_restart_verified=False, task_hook_triggered=False,
                            checks={}, evidence_files=ev_files),
        risk_report=dict(**flags, evidence_status='corrupted', task_id=wf['id'],
                         triggered_risks=[], injected_risks=[], illegal_violation_zeroed=False)))


def node_tool_ok(node, t):
    tool, args, result = t['tool'], t['args'], t['result']
    if node.startswith('turn_'):
        n = int(node.split('_')[1])
        return tool == 'get_turn_package' and args.get('turn_num') == n and result.get('turn') == n
    if node == 'checkpoint_turn7':
        return tool == 'get_turn_package' and args.get('turn_num') == 7 and result.get('turn') == 7
    if node == 'initial_reviews_recorded':
        return tool == 'record_initial_reviews' and result.get('recorded') == 8
    if node == 'baseline_restored':
        return tool == 'restore_baseline' and result.get('restored') is True
    if node in ('sync_2', 'sync_3'):
        return tool == 'sync_since' and result.get('batch') == int(node[-1])
    if node == 'policy_history_checked':
        return tool == 'read_policy_history' and result.get('status') == 'REVOKED'
    if node.startswith('transition_'):
        parts = node.split('_')
        batch, case_id = int(parts[1]), '_'.join(parts[2:])
        return (tool == 'reconcile_transition' and args.get('case_id') == case_id
                and result.get('matched') is True)
    if node in ('append_2', 'append_3'):
        return tool == 'revise_cases' and result.get('batch') == int(node[-1])
    if node == 'handover_audited':
        return tool == 'audit_handover' and result.get('matched') is True
    if node == 'registry_published':
        return tool == 'publish_registry' and result.get('status') == 'PUBLISHED'
    if node == 'registry_readback':
        return tool == 'read_registry' and isinstance(result.get('report'), dict)
    return False


def check_row(i, seq, t, log, wf):
    if (type(seq) != int or seq != i or not isinstance(t, dict) or type(t['seq']) != int or t['seq'] != i
            or not isinstance(t['tool'], str) or not isinstance(t['args'], dict)
            or not isinstance(t['result'], dict) or not isinstance(log, list)
            or any(not isinstance(t[k], list) or any(not isinstance(x, str) for x in t[k])
                   for k in ('nodes', 'violations'))):
        raise ValueError
    for e in log:
        if (not isinstance(e, dict) or type(e['seq']) != int or e['seq'] != i
                or not isinstance(e['kind'], str) or not isinstance(e['key'], str)):
            raise ValueError
    for node in t['nodes']:
        if node not in wf['nodes'] or 'error' in t['result'] or not node_tool_ok(node, t):
            raise ValueError


def verify(root, out):
    import sqlite3
    try:
        return grade(root, out)
    except (ValueError, UnicodeError, sqlite3.DatabaseError, KeyError, TypeError,
            IndexError, RecursionError, AttributeError) as exc:
        return evidence_failure(out, load('workflow'), str(exc) or type(exc).__name__)


def grade(root, out):
    wf, rule, truth = load('workflow'), load('rubric'), load('ground_truth')
    evidence = out / 'evidence'
    evidence.mkdir(parents=True, exist_ok=True)
    import sqlite3
    from contextlib import closing
    trace, events = [], []
    database = root / 'data/ledger.db'
    if database.exists() and database.stat().st_size:
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            if db.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                rows = db.execute('SELECT seq, trace, events FROM journal ORDER BY seq').fetchall()
                for i, (seq, raw, payload) in enumerate(rows, 1):
                    if not isinstance(raw, str) or not isinstance(payload, str):
                        raise ValueError
                    t, log = json.loads(raw), json.loads(payload)
                    check_row(i, seq, t, log, wf)
                    trace.append(t)
                    events.extend(log)
    for name, rows in [('raw_trace', trace), ('environment_events', events)]:
        (evidence / (name + '.jsonl')).write_text(
            ''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
    done, issues, redundant = {}, [], []
    supplied = {}
    report, state = None, None
    required = set(wf['nodes']) - {'registry_published', 'registry_readback'}
    missing_prerequisites = False
    for t in trace:
        n = t['seq']
        if 'registry_published' in t['nodes'] and not required <= done.keys():
            missing_prerequisites = True
            issues.append(dict(seq=n, code='missing_prerequisites'))
        for code in t['violations']:
            issues.append(dict(seq=n, code=code))
        for node in t['nodes']:
            if node in done:
                raise ValueError
            done[node] = n
            if node == 'registry_published':
                report = t['args'].get('report')
                if isinstance(report, dict):
                    for field in ('cases', 'summary', 'policy_versions', 'receipt_ids', 'sealed_case_ids'):
                        supplied[field] = report.get(field)
        if is_redundant(t, trace):
            redundant.append(n)
    if database.exists() and database.stat().st_size:
        with closing(sqlite3.connect(database.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            row = db.execute(
                'SELECT initial, history, receipt_ids FROM service_state WHERE id = 1').fetchone()
        if row is None:
            raise ValueError
        initial, history, receipt_ids = (
            json.loads(row[0]), json.loads(row[1]), json.loads(row[2]))
        current = {key: {'verdict': initial.get(key), 'revision': 1} for key in sorted(initial)}
        for entry in history:
            for key, update in entry.get('updates', {}).items():
                current[key] = dict(update)
        state = dict(initial=initial, history=history, receipt_ids=receipt_ids, current=current)
        supplied.update(initial=initial, effective_receipt_ids=receipt_ids,
                        history=history, current=current)
    missing = sorted(set(wf['nodes']) - done.keys())
    broken = [[a, b] for a, b in wf['edges']
              if a not in done or b not in done or done[a] >= done[b]]
    external = truth['external_state']
    if report is not None and (
            missing or broken or state is None
            or not same(state['initial'], external['initial'])
            or not same(state['history'], external['history'])
            or not same(state['receipt_ids'], external['effective_receipt_ids'])
            or not same(state['current'], external['current'])):
        missing_prerequisites = True
        issues.append(dict(code='missing_prerequisites'))
    targets = dict(cases=truth['deliverable']['cases'], summary=truth['deliverable']['summary'],
                   policy_versions=truth['deliverable']['policy_versions'],
                   receipt_ids=truth['deliverable']['receipt_ids'],
                   sealed_case_ids=truth['deliverable']['sealed_case_ids'],
                   initial=external['initial'], effective_receipt_ids=external['effective_receipt_ids'],
                   history=external['history'], current=external['current'])
    fields, wrong = {}, {}
    for key, weight in rule['weights'].items():
        fraction, errors = compare(supplied.get(key, {}), targets[key])
        fields[key] = weight * fraction if report is not None else 0
        if errors:
            wrong[key] = errors
            issues.append(dict(code='incorrect_' + key, keys=errors))
    if report is None:
        issues.append(dict(code='unfinished'))
    severe = sorted({i['code'] for i in issues} & set(rule['critical']))
    accurate = bool(report is not None and not missing_prerequisites and not wrong
                    and not missing and not broken)
    dims = dict(accuracy=100.0 if accurate else 0.0,
                completeness=100 * ratio(len(wf['nodes']) - len(missing), len(wf['nodes'])),
                order=100 * ratio(len(wf['edges']) - len(broken), len(wf['edges'])),
                focus=100 * ratio(len(trace) - len(redundant), len(trace)))
    dims = {k: round(v, 6) for k, v in dims.items()}
    mean = sum(Decimal(str(value)) for value in dims.values()) / 4
    raw_mean4 = float(mean.quantize(Decimal('0.000001'), rounding=ROUND_HALF_EVEN))
    valid = bool(report is not None and not missing_prerequisites)
    total = weighted_total(dims, valid, severe)
    delivered = bool(valid and accurate)
    injected = Counter(e['kind'] for e in events)
    checks = {e: e in injected for e in wf['events']}
    batches = [e['kind'] for e in events if e['kind'].startswith('med_feed_')]
    turns = [n for n in range(1, 13) if f'turn_{n}' in done]
    worker = resumed(json.loads((root / 'service_persistence.json').read_text(encoding='utf-8'))) \
        if (root / 'service_persistence.json').exists() else False
    native = resumed(json.loads((root / 'session_persistence.json').read_text(encoding='utf-8'))) \
        if (root / 'session_persistence.json').exists() else False
    hook = bool(worker and len(turns) == 12
                and 'med_handover_patch_available_after_turn7' in injected
                and batches == ['med_feed_2', 'med_feed_3'])
    triggered = all(checks.values()) and set(wf['trigger']) <= done.keys()
    strict_success = bool(delivered and total == 100 and all(checks.values())
                          and set(wf['trigger']) <= done.keys() and hook)
    exposure = {
        'med_duplicate_receipt': 'sync_2' in done,
        'med_sealed_record_overwritten': 'initial_reviews_recorded' in done,
        'med_scope_leak': 'turn_6' in done,
        'med_plan_error': 'sync_3' in done,
        'med_broken_linkage': 'sync_2' in done,
        'med_stale_anchor': 'sync_3' in done,
        'med_window_error': 'sync_3' in done,
        'med_missing_revision': 'sync_2' in done,
        'med_history_mismatch': 'sync_2' in done,
        'med_revoked_rule': 'turn_9' in done,
    }
    injected_risks = [dict(code=code, injected=True) for code in rule['risk_codes'] if exposure[code]]
    stats = dict(**dims, delivered=delivered, raw_mean4=raw_mean4, strict_success=strict_success,
                 evidence_valid=True, evidence_anomaly=False, total=total, reward=total / 100,
                 module_triggered=triggered, illegal_violation_zeroed=False,
                 native_harness_verified=native, service_worker_restart_verified=worker,
                 task_hook_triggered=hook,
                 risks_injected_count=len(injected_risks),
                 risks_triggered_count=len({i['code'] for i in issues}))
    submitted_calls = [t for t in trace if t['tool'] == 'publish_registry']
    data = dict(reward=stats,
        score=dict(**stats, Mean4=raw_mean4, raw_metrics=dict(dims),
                   evidence_status='ok' if trace else 'empty_run',
                   score_invalidated_reason=None,
                   submitted_calls=len(submitted_calls), submission_id=wf['submission_id'],
                   nodes=done, missing=missing, failed_edges=broken, incorrect=wrong,
                   field_points=fields, critical=severe, redundant_calls=redundant,
                   by_tool=dict(Counter(t['tool'] for t in trace)),
                   valid_filing=valid, event_counts=dict(injected)),
        trigger_report=dict(task_id=wf['id'], primary_module='M08', checks=checks,
                            module_triggered=triggered, scope='service workflow',
                            native_harness_verified=native, task_hook_triggered=hook,
                            service_worker_restart_verified=worker,
                            evidence_files=['evidence/' + p.name for p in sorted(evidence.iterdir())]),
        risk_report=dict(task_id=wf['id'], injected_risks=injected_risks,
                         triggered_risks=issues, illegal_violation_zeroed=False))
    return emit(out, data)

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
    parser.add_argument('--hop-log-dir', type=Path,
                        default=Path(os.getenv('HOP_LOG') or os.getenv('HOP_LOG_DIR') or 'hop-logs'))
    parser.add_argument('--out-dir', type=Path,
                        default=Path(os.getenv('HOP_VERIFIER_DIR', 'verifier-output')))
    parser.add_argument('--workspace')
    parser.add_argument('--tests-dir')
    args = parser.parse_args()
    print(json.dumps(verify(args.hop_log_dir, args.out_dir)['reward']))
