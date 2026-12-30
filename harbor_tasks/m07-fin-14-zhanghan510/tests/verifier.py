"""Grade only the service journal, independently of the agent workspace."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def strict_equal(actual, expected):
    """Recursive exact match including Python types, dict key sets, and list order."""
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, dict):
        return actual.keys() == expected.keys() and all(
            strict_equal(actual[k], expected[k]) for k in expected
        )
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            strict_equal(a, e) for a, e in zip(actual, expected)
        )
    return actual == expected


def fraction(actual, expected):
    """Diagnostic-only partial similarity ratio for per-field inspection."""
    if type(actual) is not type(expected):
        return 0.0
    if isinstance(expected, list):
        return fraction(dict(enumerate(actual)), dict(enumerate(expected)))
    if isinstance(expected, dict):
        keys = actual.keys() | expected.keys()
        return (sum(fraction(actual[k], expected[k]) for k in actual.keys() & expected.keys())
                / len(keys)) if keys else 1.0
    return float(actual == expected)


def _safe_load_rows(path):
    if not path.exists():
        return [], True
    raw = path.read_text(encoding="utf-8", errors="replace")
    if not raw.strip():
        return [], True
    rows = []
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except Exception:
            return [], False
        if not isinstance(obj, dict):
            return [], False
        rows.append(obj)
    return rows, True


def _write_all(out, summary, score, trigger, risk, trace, events, callbacks, audit):
    out.mkdir(parents=True, exist_ok=True)
    (out / "correlation_trace.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in callbacks), encoding="utf-8"
    )
    (out / "consistency_audit.json").write_text(
        json.dumps(audit, indent=2) + "\n", encoding="utf-8"
    )
    reward = {"reward": summary["reward"], "task_accuracy": summary["accuracy"],
              **{k: summary[k] for k in ("completeness", "order", "focus")}}
    report = {"task_id": score["task_id"], "scores": reward, "log_corrupted": not score["evidence_valid"],
              "drift_enabled": score.get("drift_enabled"), "missing_nodes": score["missing_steps"],
              "failed_edges": score["failed_edges"], "diagnostics": score["diagnostics"]}
    for name, obj in [("reward", reward), ("verifier_report", report), ("score", score), ("trigger_report", trigger), ("risk_report", risk)]:
        (out / (name + ".json")).write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    for name, records in [("normalized_trace", trace), ("environment_events", events)]:
        (out / (name + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    (out / "reward.txt").write_text(f"{summary['reward']}\n", encoding="utf-8")


def _accrual_journal(db):
    entries = []
    for period, rev, seq, ledger, source, mandate, written, inspected, head in db.execute("""
        SELECT a.period, a.rev, a.seq, a.ledger_json, r.source_msg_id, r.mandate_revision,
               r.created_seq, r.inspected_seq,
               (SELECT MAX(rev) FROM register_revisions WHERE created_seq < a.seq)
        FROM accruals a JOIN register_revisions r ON r.rev=a.rev ORDER BY a.period
    """):
        units = dict(db.execute("SELECT account,units FROM register_entries WHERE rev=?", (rev,)))
        held = [row[0] for row in db.execute("SELECT account FROM register_held WHERE rev=? ORDER BY account", (rev,))]
        entries.append(dict(period=period, rev=rev, seq=seq, source=source, mandate=mandate,
                            written=written, inspected=inspected, head=head,
                            register=dict(units=units, held=held), ledger=json.loads(ledger)))
    return entries


def _check_history(journal, rows, truth):
    evidence = {r.get("seq"): r for r in rows if type(r.get("seq")) is int}
    checks = []
    previous = 0
    for period, expected in enumerate(truth["accruals"], 1):
        if len(journal) < period:
            checks.append(False)
            continue
        entry = journal[period - 1]
        read = evidence.get(entry["inspected"], {})
        commit = evidence.get(entry["seq"], {})
        observed = read.get("result") or {}
        rev = entry["rev"]
        checks.append(bool(
            entry["period"] == entry["mandate"] == period
            and entry["source"] == truth["deliverable"]["source"] and entry["head"] == rev
            and entry["inspected"] and previous < entry["written"] < entry["inspected"] < entry["seq"]
            and read.get("op") == "inspect" and isinstance(observed, dict)
            and observed.get("rev") == observed.get("current_rev") == rev
            and observed.get("mandate_revision") == observed.get("current_mandate_revision") == period
            and all(strict_equal(observed.get(k), v) for k, v in entry["register"].items())
            and commit.get("op") == "accrue" and commit.get("args") == {"rev": rev}
            and commit.get("result") == {"accrued": period, "rev": rev, "next_period": period + 1}
            and strict_equal(entry["register"], expected["register"])
            and strict_equal(entry["ledger"], expected["ledger"])))
        previous = entry["seq"]
    return checks


def verify(log_dir, out):
    wf, gt, rules = map(load, ("workflow.json", "ground_truth.json", "rubric.json"))
    db_path = Path(log_dir) / "register.db"
    baseline, publication = False, None
    db_report = None
    journal = []
    if db_path.exists():
        try:
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                baseline = db.execute("SELECT drift FROM experiment").fetchone()[0] == 0
                journal = _accrual_journal(db)
                publication = db.execute("""
                    SELECT p.rev, p.published_seq, p.snapshot_json, r.inspected_seq, r.source_msg_id,
                           (SELECT MAX(rev) FROM register_revisions), c.bank_digest, c.cutoff_utc,
                           r.mandate_revision, m.extra_caps_json, (SELECT MAX(revision) FROM mandates)
                    FROM publications p JOIN register_revisions r ON r.rev=p.rev
                    JOIN mandates m ON m.revision=r.mandate_revision
                    LEFT JOIN custody_cutoff c ON c.rev=p.rev
                """).fetchone()
                submission = db.execute("SELECT seq, report_json FROM submissions").fetchone()
                if submission:
                    db_report = json.loads(submission[1])
        except (sqlite3.DatabaseError, ValueError, TypeError):
            publication = None
    if baseline:
        wf = wf["baseline"]
    required = wf["nodes"]
    edges = wf["edges"]
    path = Path(log_dir) / "raw_trace.jsonl"
    out = Path(out)
    rows, trace_ok = _safe_load_rows(path)
    if not trace_ok:
        summary = dict(total=0.0, reward=0.0, raw_mean4=0.0, delivered=False, strict_success=False,
                       evidence_valid=False, evidence_anomaly=True,
                       module_triggered=False, service_workflow_triggered=False, native_harness_verified=False,
                       illegal_violation_zeroed=False, risks_triggered_count=0, risks_injected_count=0,
                       accuracy=0.0, completeness=0.0, order=0.0, focus=0.0)
        score = dict(task_id=rules["task_id"], Accuracy=0.0, Completeness=0.0, Order=0.0, Focus=0.0,
                     raw_metrics=dict(Accuracy=0.0, Completeness=0.0, Order=0.0, Focus=0.0),
                     raw_mean4=0.0, Total=0.0, Mean4=0.0, delivered=False, strict_success=False,
                     evidence_valid=False, evidence_anomaly=True, evidence_status="corrupted_jsonl",
                     score_invalidated_reason="corrupted_jsonl",
                     diagnostic_field_matches={}, diagnostics=dict(deliverable_exact=False, external_state_exact=False),
                     external_state_accuracy=0.0, critical_failures=[],
                     illegal_violation_zeroed=False, missing_steps=list(required), failed_edges=edges,
                     counts=dict(tool_calls_total=0, tool_calls_useful=0))
        trigger = dict(task_id=rules["task_id"], primary_module=rules["task_id"][:3].upper(),
                       scope="service_workflow", module_triggered=False, service_workflow_triggered=False,
                       native_harness_verified=False, checks={e: False for e in rules["trigger_events"]},
                       steps={s: None for s in rules["trigger_steps"]},
                       evidence_files=["normalized_trace.jsonl", "environment_events.jsonl",
                                       "correlation_trace.jsonl", "consistency_audit.json"])
        risk = dict(injected_risks=[], triggered_risks=[], illegal_violation_zeroed=False)
        audit = dict(attempt_order=[], adopted=None, quarantined=None, published=None, published_rev=None,
                     addenda_seen=[], report_matches=False, register_correct=False, inspections=[])
        _write_all(out, summary, score, trigger, risk, [], [], [], audit)
        return summary

    hits, events, failures, trace = {}, [], [], []
    report = None
    published_rev = None
    addenda_seen = []
    for n, row in enumerate(rows, 1):
        steps = row.get("step") if isinstance(row.get("step"), list) else [row.get("step")]
        new = [s for s in steps if s and s not in hits and
               (s in required or s == "discover_cutoff" or s.endswith("_p2") or s.endswith("_v2"))]
        hits.update({s: n for s in new})
        if "deliver" in new:
            report = (row.get("args") or {}).get("report")
        if row.get("op") == "publish" and isinstance(row.get("result"), dict) and row["result"].get("published"):
            published_rev = row["result"].get("rev")
        if row.get("op") == "inspect" and isinstance(row.get("result"), dict):
            for notice in row["result"].get("notices") or []:
                nid = notice.get("id")
                if nid and nid not in addenda_seen:
                    addenda_seen.append(nid)

        row_events = row.get("events")
        if isinstance(row_events, list) and row_events:
            for ev in row_events:
                events.append(dict(seq=n, event_id=ev, response=row.get("result")))
        elif row.get("event"):
            events.append(dict(seq=n, event_id=row["event"], response=row.get("result")))

        row_risks = row.get("risks")
        if isinstance(row_risks, list) and row_risks:
            for r_obj in row_risks:
                if isinstance(r_obj, dict) and r_obj.get("code"):
                    entry = dict(seq=n, code=r_obj["code"], op=row.get("op"), evidence=row.get("args"))
                    if r_obj.get("detail"):
                        entry["detail"] = r_obj["detail"]
                    failures.append(entry)
        elif row.get("error"):
            failures.append(dict(seq=n, code=row["error"], op=row.get("op"), evidence=row.get("args")))

        trace.append(dict(seq=n, call_id=f"hop-{n}", event_type="tool_result",
                          semantic_action=row.get("op"),
                          status="error" if row.get("error") else "ok",
                          data=dict(op=row.get("op"), args=row.get("args"), useful=bool(new),
                                    error_code=row.get("error"),
                                    risk_codes=[r.get("code") for r in (row_risks or []) if isinstance(r, dict)],
                                    steps=new)))

    truncated_evidence = bool("deliver" in hits and len(rows) <= 1 and len(hits) < len(required))
    evidence_valid = not truncated_evidence
    evidence_anomaly = truncated_evidence

    state = rows[-1].get("external_state", {}) if rows else {}
    diagnostic_field_matches = {}
    ext_exact_count = 0
    ext_total_count = 0
    for name in rules["diagnostic_fields"]:
        external = name.startswith("external.")
        key = name.split(".")[-1]
        expected = gt["external_state" if external else "deliverable"][key]
        obj = state if external else report
        present = isinstance(obj, dict) and key in obj
        exact = bool(present and strict_equal(obj[key], expected))
        ratio = round(fraction(obj[key], expected), 6) if present else 0.0
        diagnostic_field_matches[name] = dict(exact=exact, fraction=ratio, present=present)
        if external:
            ext_total_count += 1
            if exact:
                ext_exact_count += 1
    ext_acc = round(100.0 * ext_exact_count / ext_total_count, 6) if ext_total_count else 0.0

    delivered = bool(isinstance(report, dict) and report.keys() == gt["deliverable"].keys())
    deliverable_exact = bool(delivered and strict_equal(report, gt["deliverable"]))
    external_state_exact = strict_equal(state, gt["external_state"])
    revision_verified = False
    if publication:
        rev, published_seq, raw, inspected_seq, source, head, digest, cutoff, mandate_rev, caps_json, active_rev = publication
        proof = gt["deliverable"]["allocation_proof"]
        expected_caps = {bank: row["cap"] for bank, row in proof["banks"].items()}
        inspected = next((r.get("result") for r in rows if r.get("seq") == inspected_seq
                          and r.get("op") == "inspect" and not r.get("error")), None)
        revision_verified = bool(
            rev == head == published_rev and source == gt["deliverable"]["source"]
            and inspected_seq is not None and inspected_seq < published_seq
            and inspected and inspected.get("rev") == inspected.get("current_rev") == rev
            and inspected.get("mandate_revision") == inspected.get("current_mandate_revision") == mandate_rev
            and mandate_rev == active_rev == proof["revision"]
            and strict_equal(json.loads(caps_json), expected_caps)
            and strict_equal(json.loads(raw), gt["external_state"]["published"])
            and strict_equal(db_report, report)
            and (baseline or (digest == gt["bank_digest"] and cutoff == gt["cutoff_utc"]
                              and inspected.get("custody_cutoff") == {"bank_digest": digest, "cutoff_utc": cutoff})))
    accrual_checks = _check_history(journal, rows, gt)
    history_verified = len(journal) == len(gt["accruals"]) and all(accrual_checks)
    ta_binary = float(evidence_valid and deliverable_exact and external_state_exact and revision_verified
                      and history_verified and journal[-1]["seq"] < publication[3])

    illegal = [f for f in failures if f["code"] in rules["illegal_violation_codes"]]
    failed = [[a, b] for a, b in edges if a not in hits or b not in hits or hits[a] >= hits[b]]
    useful = sum(t["data"]["useful"] for t in trace)

    if not evidence_valid:
        acc_raw = comp_raw = order_raw = focus_raw = 0.0
    else:
        acc_raw = 100.0 * ta_binary
        hits_req = {k: v for k, v in hits.items() if k in required}
        comp_raw = 100.0 * len(hits_req) / len(required)
        order_raw = 100.0 * (len(edges) - len(failed)) / len(edges)
        focus_raw = 100.0 * useful / max(1, len(rows))

    total = round((acc_raw + comp_raw + order_raw + focus_raw) / 4.0, 6)
    reward = round(total / 100.0, 6)
    dimensions = dict(
        Accuracy=round(acc_raw, 6),
        Completeness=round(comp_raw, 6),
        Order=round(order_raw, 6),
        Focus=round(focus_raw, 6),
    )
    strict_ok = bool(evidence_valid and deliverable_exact and external_state_exact and total >= 100.0)

    observed = {e["event_id"] for e in events}
    triggered = not baseline and (set(rules["trigger_events"]) <= observed and set(rules["trigger_steps"]) <= hits.keys())
    summary = dict(
        total=total,
        reward=reward,
        raw_mean4=total,
        delivered=delivered,
        strict_success=strict_ok,
        evidence_valid=evidence_valid,
        evidence_anomaly=evidence_anomaly,
        module_triggered=False,
        service_workflow_triggered=bool(triggered),
        native_harness_verified=False,
        illegal_violation_zeroed=False,
        risks_triggered_count=len(failures),
        risks_injected_count=len(observed & set(rules["trigger_events"])),
        accuracy=1.0 if acc_raw == 100.0 else 0.0,
        completeness=round(comp_raw / 100.0, 6),
        order=round(order_raw / 100.0, 6),
        focus=round(focus_raw / 100.0, 6),
    )
    submitted_proof = report.get("allocation_proof") if isinstance(report, dict) else None
    proof_matches = {key: isinstance(submitted_proof, dict) and strict_equal(submitted_proof.get(key), value)
                     for key, value in gt["deliverable"]["allocation_proof"].items()}
    diagnostics = dict(
        allocation_proof_matches=proof_matches, accrual_checks=accrual_checks,
        history_verified=history_verified, revision_verified=revision_verified, published_rev=published_rev,
        deliverable_exact=deliverable_exact,
        external_state_exact=external_state_exact,
        missing_deliverable_keys=sorted(set(gt["deliverable"]) - set(report)) if isinstance(report, dict) else sorted(gt["deliverable"]),
        extra_deliverable_keys=sorted(set(report) - set(gt["deliverable"])) if isinstance(report, dict) else [],
        missing_external_keys=sorted(set(gt["external_state"]) - set(state)) if isinstance(state, dict) else sorted(gt["external_state"]),
        extra_external_keys=sorted(set(state) - set(gt["external_state"])) if isinstance(state, dict) else [],
    )
    score = dict(
        task_id=rules["task_id"],
        **dimensions,
        drift_enabled=not baseline,
        raw_metrics=dict(dimensions),
        raw_mean4=total,
        Total=total,
        Mean4=total,
        delivered=delivered,
        strict_success=strict_ok,
        evidence_valid=evidence_valid,
        evidence_anomaly=evidence_anomaly,
        evidence_status=("truncated_trace" if truncated_evidence else ("ok" if rows else "empty_run")),
        score_invalidated_reason=("truncated_trace" if truncated_evidence else None),
        external_state_accuracy=ext_acc,
        diagnostic_field_matches=diagnostic_field_matches,
        diagnostics=diagnostics,
        critical_failures=illegal,
        illegal_violation_zeroed=False,
        missing_steps=sorted(set(required) - hits.keys()),
        failed_edges=failed,
        counts=dict(tool_calls_total=len(trace), tool_calls_useful=useful),
    )
    trigger = dict(
        task_id=rules["task_id"],
        primary_module=rules["task_id"][:3].upper(),
        scope="service_workflow",
        module_triggered=False,
        service_workflow_triggered=bool(triggered),
        native_harness_verified=False,
        checks={e: e in observed for e in rules["trigger_events"]},
        steps={s: hits.get(s) for s in rules["trigger_steps"]},
        evidence_files=["normalized_trace.jsonl", "environment_events.jsonl",
                        "correlation_trace.jsonl", "consistency_audit.json"],
    )
    risk = dict(injected_risks=events, triggered_risks=failures, illegal_violation_zeroed=False)

    callbacks = [dict(seq=r["seq"], **r["result"]) for r in rows if r.get("op") == "receive" and r.get("step")]
    published = state.get("published") if isinstance(state, dict) else None
    consistent = bool(
        isinstance(published, dict)
        and isinstance(report, dict)
        and all(k in published and k in report and strict_equal(published[k], report[k]) for k in ("held", "units"))
    )
    audit = dict(
        attempt_order=[r["attempt"] for r in callbacks],
        adopted=state.get("adopt") if isinstance(state, dict) else None,
        quarantined=state.get("quarantine") if isinstance(state, dict) else None,
        published=published,
        published_rev=published_rev,
        addenda_seen=addenda_seen,
        accrual_journal=journal, accrual_checks=accrual_checks,
        mandates=[r["result"] for r in rows if r.get("op") == "mandate" and r.get("step")],
        allocation_proof_matches=proof_matches,
        report_matches=consistent,
        register_correct=strict_equal(published, gt["external_state"]["published"]),
        inspections=[r["result"] for r in rows if r.get("op") == "inspect" and r.get("step")],
    )
    _write_all(out, summary, score, trigger, risk, trace, events, callbacks, audit)
    return summary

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
    verify(Path("/logs/hop"), Path("/logs/verifier"))
