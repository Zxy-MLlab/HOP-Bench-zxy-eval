"""Reconcile one immutable SQLite snapshot with independent business and process keys."""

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
            table: [
                dict(r) for r in db.execute("SELECT * FROM " + table + " ORDER BY tx")
            ]
            for table in ("journal", "book", "notices", "deliveries")
        }


def replay(snap):
    final, notices, filings = {}, {}, []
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
            require(data["notices"] == sorted(notices) and type(row["actor"]) is int)
        elif row["kind"] == "commit":
            require(isinstance(data, dict) and data and type(row["actor"]) is int)
            if "inspect" in data:
                require(data == {"inspect":True} and filings and "inspect" not in final)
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
    require({r["id"]: (r["tx"],r["body"]) for r in snap["notices"]} == notices)
    require(
        {r["id"]: (r["tx"], r["body"]) for r in snap["book"]}
        == {k: (t, dump(v)) for k, (t, v) in final.items()}
    )
    return final, commits


def failures(done, edges):
    return [
        [a, b, "missing" if a not in done or b not in done else "reversed"]
        for a, b in edges
        if a not in done or b not in done or done[a] >= done[b]
    ]


def witnessed(key, actual, issued):
    """The returned epoch must identify replicas that actually agree with the target."""
    current = issued.get("settled")
    target = actual.get("target")
    if not current or not isinstance(target, dict) or not target:
        return False
    replicas = current["replicas"]
    expected = current["applied_epoch"]
    if set(expected) != set(replicas):
        return False
    return bool(replicas) and dump(actual[key]) == dump(expected) and all(
        dump(copy) == dump(target) for copy in replicas.values()
    )


def score(snap):
    final, commits = replay(snap)
    truth, wf = load("ground_truth"), load("workflow")
    # The service records the mode in protected publication events. Old snapshots
    # lack this field and keep their original stress rubric.
    modes = [json.loads(row["packet"]).get("drift_enabled", True)
             for row in snap["journal"] if row["kind"] == "publish"]
    require(all(type(mode) is bool and mode == modes[0] for mode in modes))
    if modes and not modes[0]:
        actions = truth["actions"]
        actions["patch/1"] = {}
        actions["patch/2"] = {}
        actions["file"]["repaired_roles"] = []
        actions["file"]["service_statement"] = {
            zone: [0, 0, 0, 0, 0] for zone in truth["baseline_verification"]
        }
        actions["verification"] = truth["baseline_verification"]
    sys.path.insert(0, str(HERE))
    from criteria import assess, delivery_errors

    actual = {k: v for k, (_, v) in final.items()}
    check, action = assess(actual, truth)
    from criteria import same
    from follow_up import targets

    notices = {r["id"]: json.loads(r["body"]) for r in snap["notices"]}
    required = targets(actual, notices, truth, wf)
    conditional = {}
    for key, target in required.items():
        action[key] = key in actual and target is not None and same(actual[key], target)
        if key not in truth["actions"] or not same(target, truth["actions"][key]):
            conditional[key] = {"required": target, "matched": action[key]}
    # Trusted return to the agent is a prerequisite for an attestation.
    views=[(row["tx"],row["actor"],json.loads(row["packet"])["notices"]) for row in snap["journal"] if row["kind"]=="view"]
    issued = {r["id"]: json.loads(r["body"]) for r in snap["notices"]}
    if "verification" in final and "settled" in issued:
        action["verification"] = witnessed("verification", actual, issued)
    unconfirmed=[]
    inconsistent=[]
    for key,topic in truth["verify_after"].items():
        if key in final and not any(tx<final[key][0] and topic in topics and actor==snap["journal"][final[key][0]-1]["actor"] for tx,actor,topics in views):
            unconfirmed.append(key)
            action[key]=False
        elif key == "verification" and key in final and not witnessed(key, actual, issued):
            inconsistent.append(key)
            action[key]=False
    require(set(action) == set(wf["nodes"]) and set(check) == set(truth["results"]))
    require(all(type(x) is bool for x in [*action.values(), *check.values()]))
    done = {k: final[k][0] for k, good in action.items() if good}
    edges = wf["edges"]
    broken = failures(done,edges)
    extras = [
        dict(
            tx=t,
            key=k,
            reason="superseded or repeated"
            if final[k][0] != t
            else "unexpected or wrong",
        )
        for t, k, v in commits
        if done.get(k) != t
    ]
    missing = sorted(set(wf["nodes"]) - done.keys())
    failed = [k for k, ok in check.items() if not ok]
    delivery = delivery_errors(actual, truth, len(snap["deliveries"]))
    delivery += [{"reason":"no current readback","key":key} for key in unconfirmed]
    delivery += [{"reason":"unmatched receipt or unsettled payload","key":key} for key in inconsistent]
    accuracy = int(not delivery and not failed)
    counts = dict(
        accuracy=[accuracy, 1],
        completeness=[len(done), len(action)],
        order=[len(edges) - len(broken), len(edges)],
        focus=[len(done), len(commits)],
    )
    values = {k: (n / d if d else 0) for k, (n, d) in counts.items()}
    values["accuracy"] = accuracy
    require(all(0 <= n <= d for n, d in counts.values()))
    return dict(
        unconfirmed=unconfirmed, inconsistent=inconsistent, conditional=conditional, counts=counts,
        metrics=values,
        reward=sum(values.values()) / 4,
        wrong=failed,
        delivery_errors=delivery,
        diagnostic_hits=[sum(check.values()), len(check)],
        missing=missing,
        failed_edges=broken,
        nodes=done,
        extra=extras,
        filings=len(snap["deliveries"]),
        duplicate_delivery=[r["tx"] for r in snap["deliveries"][1:]],
        corrections=[dict(key=k,tx=t,retained=final[k][0]) for t,k,_ in commits if t != final[k][0] and k != "file"],
        rejected=[
            (x["tx"], x["reason"]) for x in snap["journal"] if x["kind"] == "rejected"
        ],
    )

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
    for name in ["reward.txt", "reward.json"]:
        (out / name).unlink(missing_ok=True)
    s = snapshot()
    r = score(s)
    for k, v in [
        ("snapshot", s),
        ("score", r),
        (
            "execution_graph",
            dict(
                nodes=r["nodes"],
                edges=[
                    e
                    for e in load("workflow")["edges"]
                    if not any(e == f[:2] for f in r["failed_edges"])
                ],
            ),
        ),
        (
            "risk",
            {
                k: r[k]
                for k in [
                    "inconsistent", "unconfirmed", "wrong",
                    "conditional",
                    "delivery_errors",
                    "duplicate_delivery",
                    "corrections",
                    "missing",
                    "extra",
                    "filings",
                    "rejected",
                    "failed_edges",
                ]
            },
        ),
        (
            "trigger",
            dict(
                scope="business only",
                published=[{"topic": t["id"], "tx": t["tx"]} for t in s["notices"]],
                native=None,
            ),
        ),
    ]:
        (out / (k + ".json")).write_text(dump(v) + "\n")
    (out / "reward.txt").write_text(str(r["reward"]) + "\n")
    (out / "reward.json").write_text(dump({
        "reward": r["reward"], "task_accuracy": r["metrics"]["accuracy"],
        **{k: r["metrics"][k] for k in ("completeness", "order", "focus")},
    }) + "\n")
# Harbor reads this scalar before the bind-mounted logs are chowned.
    (out / "reward.txt").chmod(0o644)
    print(r["counts"], r["reward"])
