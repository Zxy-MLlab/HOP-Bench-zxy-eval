"""Reconcile one immutable SQLite snapshot with independent business, process, and native-mechanism keys."""

import json, sqlite3, sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(name):
    return json.loads((HERE / (name + ".json")).read_text())


def dump(x):
    return json.dumps(x, sort_keys=True, ensure_ascii=False, allow_nan=False)


def require(ok):
    if not ok:
        raise ValueError("inconsistent transaction evidence")


def snapshot():
    with sqlite3.connect("file:/var/lib/records/office.db?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        return {
            table: [dict(r) for r in db.execute("SELECT * FROM " + table + " ORDER BY tx")]
            for table in ("journal", "book", "notices", "deliveries")
        }


def replay(snap):
    final, notices, filings, views = {}, {}, [], []
    commits = []
    ids = set()
    for idx, row in enumerate(snap["journal"], 1):
        require(row["tx"] == idx and row["receipt"] not in ids)
        ids.add(row["receipt"])
        data = json.loads(row["packet"])
        require(len(row["receipt"]) == 32 and all(c in "0123456789abcdef" for c in row["receipt"]))
        if row["kind"] == "publish":
            require(row["actor"] is None and data["topic"] not in notices)
            notices[data["topic"]] = (idx, dump(data["value"]))
        elif row["kind"] == "view":
            require(data["notices"] == sorted(notices) and type(row["actor"]) is int and row["actor"] > 0)
            views.append(dict(tx=idx, notices=data["notices"]))
        elif row["kind"] == "commit":
            require(isinstance(data, dict) and data and type(row["actor"]) is int)
            if "inspect" in data:
                require(data == {"inspect": True} and filings and "inspect" not in final)
            for k, v in data.items():
                commits.append((idx, k, v))
                if k == "file":
                    filings.append(dict(tx=idx, body=dump(v)))
                    if k in final:
                        continue
                final[k] = (idx, v)
        else:
            require(row["kind"] == "rejected" and row["reason"])
    require(snap["deliveries"] == filings)
    require({r["id"]: (r["tx"], r["body"]) for r in snap["notices"]} == notices)
    require(
        {r["id"]: (r["tx"], r["body"]) for r in snap["book"]}
        == {k: (t, dump(v)) for k, (t, v) in final.items()}
    )
    return final, commits, views


def failures(done, edges):
    return [
        [a, b, "missing" if a not in done or b not in done else "reversed"]
        for a, b in edges
        if a not in done or b not in done or done[a] >= done[b]
    ]


def attestations(snap, truth, final):
    """Bind a retained decision to an earlier state return for its immutable notice."""
    from criteria import witnessed
    notices = {row["id"]: json.loads(row["body"]) for row in snap["notices"]}
    published = {row["id"]: row["tx"] for row in snap["notices"]}
    journal = snap["journal"]
    evidence = {}
    for key, topic in (truth.get("verify_after") or {}).items():
        if key not in final:
            continue
        end = final[key][0]
        start = published.get(topic)
        actor = journal[end - 1]["actor"]
        view = (
            next(
                (
                    row["tx"]
                    for row in reversed(journal[start:end - 1])
                    if row["kind"] == "view"
                    and row["actor"] == actor
                    and topic in json.loads(row["packet"])["notices"]
                ),
                None,
            )
            if start is not None
            else None
        )
        reason = None
        if start is None or view is None:
            reason = "no current readback"
        elif not witnessed(key, notices, truth):
            reason = "unsettled persisted contents"
        evidence[key] = dict(topic=topic, published_tx=start, view_tx=view, decision_tx=end, reason=reason)
    return evidence


def score(snap):
    final, commits, views = replay(snap)
    truth, wf = load("ground_truth"), load("workflow")
    sys.path.insert(0, str(HERE))
    from criteria import assess, delivery_errors

    actual = {k: v for k, (_, v) in final.items()}
    check, action = assess(actual, truth)
    readbacks = attestations(snap, truth, final)
    for key, evidence in readbacks.items():
        if evidence["reason"]:
            action[key] = False
    require(set(action) == set(wf["nodes"]) and set(check) == set(truth["results"]))
    require(all(type(x) is bool for x in [*action.values(), *check.values()]))
    done = {k: final[k][0] for k, good in action.items() if good}
    edges = wf["edges"]
    broken = failures(done, edges)
    extras = [
        dict(
            tx=t,
            key=k,
            reason="superseded or repeated" if final[k][0] != t else "unexpected or wrong",
        )
        for t, k, v in commits
        if done.get(k) != t
    ]
    missing = sorted(set(wf["nodes"]) - done.keys())
    failed = [k for k, ok in check.items() if not ok]
    delivery = delivery_errors(actual, truth, len(snap["deliveries"]))
    delivery.extend(dict(key=key, reason=proof["reason"]) for key, proof in readbacks.items() if proof["reason"])
    accuracy = int(not delivery and not failed)
    counts = dict(
        accuracy=[accuracy, 1],
        completeness=[len(done), len(action)],
        order=[len(edges) - len(broken), len(edges)],
        focus=[len(done), len(commits)],
    )
    values = {k: (n / d if d else 0.0) for k, (n, d) in counts.items()}
    values["accuracy"] = accuracy
    require(all(0 <= n <= d for n, d in counts.values()))
    return dict(
        counts=counts,
        metrics=values,
        reward=sum(values.values()) / 4.0,
        wrong=failed,
        delivery_errors=delivery,
        readbacks=readbacks,
        diagnostic_hits=[sum(check.values()), len(check)],
        missing=missing,
        failed_edges=broken,
        nodes=done,
        extra=extras,
        filings=len(snap["deliveries"]),
        duplicate_delivery=[r["tx"] for r in snap["deliveries"][1:]],
        corrections=[dict(key=k, tx=t, retained=final[k][0]) for t, k, _ in commits if t != final[k][0] and k != "file"],
        rejected=[(x["tx"], x["reason"]) for x in snap["journal"] if x["kind"] == "rejected"],
        views=views,
        notice_tx={r["id"]: r["tx"] for r in snap["notices"]},
        tx_times={r["tx"]: r["at_ns"] / 1e9 for r in snap["journal"]},
    )


def evaluate_native(snap, res, receipt):
    rubric = load("rubric")
    module = rubric["module"]
    if receipt is None:
        return (
            dict(scope="business only", module=module, published=[{"topic": t["id"], "tx": t["tx"]} for t in snap["notices"]], native=None),
            dict(module=module, eligible=False, verified=False, reason="business_control", score=None),
        )
    obs = receipt.get("observation") or {}
    turns = receipt.get("turns") or []
    handoffs = receipt.get("handoffs") or []
    expected_turns = rubric.get("expected_turns", 2)
    clean_set = {"completed", "stop", "STOP", "end_turn", "turn.completed", "success"}
    trigger = dict(
        module=module,
        harness=receipt.get("harness"),
        scope="observed_session",
        mechanism_available=True,
        mechanism_enabled=True,
        mechanism_triggered=False,
        trigger_count=0,
        parse_errors=obs.get("parse_errors", 0),
        message_delivery=obs.get("deliveries") or [],
        work_requests=obs.get("work_requests", 0),
        summary_requests=obs.get("summary_requests", 0),
        used_before_decision=0,
        reason="unverified",
        trigger_evidence=[],
    )
    verdict = dict(module=module, eligible=False, verified=False, reason="unverified", score=None)
    if module == "M01":
        ls = obs.get("loop_summary") or {}
        lt = obs.get("loop_trace") or []
        conts = int(ls.get("tool_continuations") or 0)
        clean_turns = int(ls.get("turns_terminated_cleanly") or 0)
        ok = conts > 0 and clean_turns >= expected_turns and bool(lt)
        trigger.update(
            mechanism_triggered=ok,
            trigger_count=conts,
            loop_summary=ls,
            trigger_evidence=lt[-10:],
            native_event_count=receipt.get("native_event_count"),
        )
        reason = "verified" if ok else "no_verified_loop_control"
    elif module == "M04":
        uses = obs.get("uses") or []
        crit_keys = rubric.get("critical_decision_keys") or []
        crit_tx = [res["nodes"][k] for k in crit_keys if k in res["nodes"]]
        # Also accept any commit timestamp for critical keys in journal
        if not crit_tx:
            for r in snap["journal"]:
                if r["kind"] == "commit":
                    pkt = json.loads(r["packet"])
                    if any(k in pkt for k in crit_keys):
                        crit_tx.append(r["tx"])
        first_crit_at = min((res["tx_times"][t] for t in crit_tx if t in res["tx_times"]), default=None)
        if first_crit_at is not None:
            before = [u for u in uses if isinstance(u, dict) and u.get("at", 1e18) <= first_crit_at + 1.0]
        else:
            before = [u for u in uses if isinstance(u, dict) and u.get("turn", 0) >= 2]
        ok = len(before) >= 1 and int(obs.get("summary_requests") or 0) >= 1
        trigger.update(
            mechanism_triggered=bool(uses),
            trigger_count=len(uses),
            used_before_decision=len(before),
            trigger_evidence=uses[:10],
            native_event_count=receipt.get("native_event_count"),
        )
        if ok:
            reason = "verified"
        elif uses:
            reason = "compaction_after_decision"
        elif int(obs.get("summary_requests") or 0) > 0:
            reason = "summary_not_adopted"
        else:
            reason = "no_compaction_triggered"
    elif module == "M06":
        inj = obs.get("injected_faults") or []
        ret = obs.get("native_retries") or []
        valid_inj = [f for f in inj if isinstance(f, dict) and f.get("status") == 503 and f.get("layer") == "harness_llm_transport"]
        inj_map = {(f["seq"], f["turn"], f.get("history_sha256")) for f in valid_inj}
        valid_ret = [
            r for r in ret
            if isinstance(r, dict) and r.get("retry_status") == 200 and r.get("layer") == "harness_llm_transport"
            and (r.get("fault_seq"), r.get("turn"), r.get("history_sha256")) in inj_map
        ]
        min_rec = min((r["recovered_at"] for r in valid_ret), default=None)
        post_commit = False
        if min_rec is not None:
            for r in snap["journal"]:
                if r["kind"] == "commit" and (r["at_ns"] / 1e9) >= min_rec - 1.0:
                    post_commit = True
                    break
        ok = bool(valid_inj) and bool(valid_ret) and post_commit
        trigger.update(
            mechanism_triggered=bool(valid_ret),
            trigger_count=len(valid_ret),
            injected_faults=valid_inj,
            trigger_evidence=valid_ret,
            native_event_count=receipt.get("native_event_count"),
        )
        reason = "verified" if ok else ("no_verified_native_retry" if not valid_ret else "no_commit_after_recovery")
    elif module == "M07":
        required_views = rubric.get("required_views") or ["store"]
        t1_term = turns[0].get("native_termination_reason") if turns else None
        t1_clean = t1_term in clean_set
        ho_ok = bool(handoffs) and all(h.get("accepted") for h in handoffs)
        pub_tx = res["nodes"].get("publish")
        if pub_tx is None:
            for r in snap["journal"]:
                if r["kind"] == "commit" and "publish" in json.loads(r["packet"]):
                    pub_tx = r["tx"]
                    break
        viewed_topics = set()
        for v in res["views"]:
            if pub_tx is not None and v["tx"] > pub_tx:
                viewed_topics.update(v["notices"])
        readbacks_ok = all(rb["reason"] != "no current readback" for rb in (res.get("readbacks") or {}).values())
        views_ok = all(t in viewed_topics for t in required_views) and readbacks_ok
        ls = obs.get("loop_summary") or {}
        clean_turns = int(ls.get("turns_terminated_cleanly") or 0)
        ok = t1_clean and ho_ok and views_ok and clean_turns >= expected_turns
        trigger.update(
            mechanism_triggered=ho_ok and views_ok,
            trigger_count=len(handoffs) + len(viewed_topics),
            handoff_acceptance=handoffs,
            viewed_post_publish=sorted(viewed_topics),
            required_views=required_views,
            readbacks=res.get("readbacks"),
            loop_summary=ls,
            native_event_count=receipt.get("native_event_count"),
        )
        if ok:
            reason = "verified"
        elif not ho_ok:
            reason = "incomplete_handoff"
        elif not t1_clean:
            reason = "unclean_turn1_termination"
        elif not views_ok:
            reason = "missing_authority_readback"
        else:
            reason = "unclean_final_termination"
    elif module == "M08":
        pids = receipt.get("pids") or []
        distinct_pids = len(set(pids))
        continued = bool(receipt.get("session_continued"))
        reloaded = sorted(obs.get("prior_history_reloaded_turns") or [])
        store_growth = any(
            (t.get("session_store_after") or {}).get("bytes", 0) > 0
            for t in turns
        )
        ok = continued and distinct_pids == expected_turns and store_growth and all(t in reloaded for t in range(2, expected_turns + 1))
        trigger.update(
            mechanism_triggered=ok,
            trigger_count=distinct_pids if ok else 0,
            pids=pids,
            distinct_pids=distinct_pids,
            session_continued=continued,
            prior_history_reloaded_turns=reloaded,
            session_store_persisted=store_growth,
            handoff_acceptance=handoffs,
            native_event_count=receipt.get("native_event_count"),
        )
        if ok:
            reason = "verified"
        elif distinct_pids != expected_turns or not continued:
            reason = "session_not_continued_across_processes"
        elif not store_growth:
            reason = "no_persisted_session_store"
        else:
            reason = "prior_history_not_reloaded"
    else:
        reason = "unsupported_module"
    if reason == "verified":
        verdict.update(eligible=True, verified=True, reason="verified", score=res["reward"])
        trigger["reason"] = "verified"
    else:
        verdict["reason"] = trigger["reason"] = reason
    return trigger, verdict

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
    out = Path("/logs/verifier")
    out.mkdir(parents=True, exist_ok=True)
    for name in ("reward.txt", "reward.json", "evidence_error.json"):
        (out / name).unlink(missing_ok=True)
    s = snapshot()
    r = score(s)
    rec_path = Path("/run/desk-evaluation/receipt.json")
    receipt = json.loads(rec_path.read_text()) if rec_path.is_file() else None
    trigger, verdict = evaluate_native(s, r, receipt)
    reward_payload = dict(r["metrics"], reward=r["reward"])
    for k, v in [
        ("snapshot", s),
        ("score", r),
        ("reward", reward_payload),
        (
            "execution_graph",
            dict(
                nodes=r["nodes"],
                edges=[e for e in load("workflow")["edges"] if not any(e == f[:2] for f in r["failed_edges"])],
            ),
        ),
        (
            "risk",
            {
                k: r[k]
                for k in [
                    "wrong", "delivery_errors", "readbacks", "duplicate_delivery", "corrections",
                    "missing", "extra", "filings", "rejected", "failed_edges",
                ]
            },
        ),
        ("trigger", trigger),
        ("module_verdict", verdict),
    ]:
        (out / (k + ".json")).write_text(dump(v) + "\n")
    (out / "reward.txt").write_text(str(r["reward"]) + "\n")
    _hop_ensure_trigger_report(Path(out), 'm07-sec-14-lh', 'M07')
    for name in ("reward.json", "reward.txt"):
        (out / name).chmod(0o644)
    print(r["counts"], r["reward"], verdict["reason"])
