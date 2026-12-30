"""Read one trusted MVCC snapshot, reconcile its history and score the final effects."""

import csv
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from criteria import inspect_report, risk


def read(name):
    return json.loads((HERE / (name + ".json")).read_text())


GOLD = read("ground_truth")
FLOW = read("workflow")
RULE = read("rubric")
TABLES = {k.split("/")[0] for k in FLOW["nodes"]} | {"bulletin"}


def require(test, reason):
    if not test:
        raise ValueError(reason)


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def denied_writes():
    """Return error classes only. Never export SQL, credentials or arbitrary messages."""
    path = Path("/var/lib/postgresql/desk/log/audit.csv")
    errors = []
    if path.is_file():
        with path.open(errors="replace", newline="") as stream:
            for r in csv.reader(stream):
                if len(r) > 12 and r[1] == "agent" and r[11] == "ERROR":
                    errors.append(dict(at=r[0], sqlstate=r[12], layer="postgresql"))
    return errors


def snapshot():
    # Only table names from the verifier's own graph are interpolated.
    selects = [
        f"'{name}',(SELECT coalesce(json_agg(t ORDER BY id),'[]') FROM public.{name} t)"
        for name in sorted(TABLES)
    ]
    query = (
        """SELECT json_build_object(
        'events',(SELECT coalesce(json_agg(j ORDER BY seq),'[]') FROM internal.audit j),
        'tables',json_build_object("""
        + ",".join(selects)
        + "))"
    )
    until = time.monotonic() + 12
    while True:
        result = json.loads(
            subprocess.check_output(
                [
                    "runuser",
                    "-u",
                    "postgres",
                    "--",
                    "psql",
                    "-XqAt",
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-d",
                    "desk",
                    "-c",
                    query,
                ],
                timeout=20,
            )
        )
        # Only the host can signal the native first-turn boundary. When it has
        # not happened, a committed intake is valid progress without a bulletin.
        pending = (Path("/run/native-handoff").exists()
                   and not Path("/run/desk-approved").exists())
        result["handoff_pending"] = pending
        if pending or len(result["tables"]["intake"]) < 8 or result["tables"]["bulletin"]:
            result["database_errors"] = denied_writes()
            return result
        require(time.monotonic() < until, "missing bulletin after committed intake")
        time.sleep(0.1)


def normalize(row):
    if row is None:
        return None
    data = {k: v for k, v in row.items() if k != "id"}
    for k in ["loans", "held_docs"]:
        if k in data and isinstance(data[k], list) and all(type(x) in (int, str) for x in data[k]):
            data[k] = sorted(data[k], key=lambda x: (type(x).__name__, x))
    return data


def validated_effects(snap):
    """Gaps in seq are valid after rollback. Transaction IDs need not be monotone."""
    tables = snap["tables"]
    require(set(tables) == TABLES, "incomplete table set")
    live, effects, txs = {}, {}, set()
    seq, tx, release = 0, None, None
    filed = False
    for ev in snap["events"]:
        require(not filed, "business change after immutable delivery")
        src, before, after = ev["src"], ev["prior"], ev["current_row"]
        require(
            src in TABLES
            and type(ev["seq"]) is int
            and ev["seq"] > seq
            and type(ev["tx"]) is int
            and bool(ev["occurred"]),
            "invalid event",
        )
        if tx != ev["tx"]:
            tx = ev["tx"]
            require(tx not in txs, "interleaved writes in serialized journal")
            txs.add(tx)
        seq = ev["seq"]
        key = src + "/" + (after or before)["id"]
        require(same(live.get(key), before), "inconsistent before-image")
        if src == "filing":
            require(
                before is None and key == "filing/final" and isinstance(after.get("report"), dict),
                "invalid filing journal",
            )
            filed = True
        if src == "bulletin":
            require(
                not release
                and key == "bulletin/r2"
                and after
                and sum(k.startswith("intake/") for k in live) == 8,
                "invalid revision boundary",
            )
            digest = hashlib.sha256(json.dumps(after["body"], sort_keys=True).encode()).hexdigest()
            require(digest == RULE["revision_sha256"], "wrong revision input")
            release = ev
        else:
            require((src == "intake") == (release is None), "event outside business period")
            tag = (tx, key)
            effect = effects.setdefault(
                tag, dict(tx=tx, key=key, prior=normalize(before), first_seq=seq)
            )
            effect.update(seq=seq, at=ev["occurred"], value=normalize(after))
        if after is None:
            del live[key]
        else:
            live[key] = after
    observed = {t + "/" + r["id"]: r for t, rows in tables.items() for r in rows}
    require(
        len(observed) == sum(map(len, tables.values())) and same(observed, live),
        "snapshot/replay mismatch",
    )
    pending = snap.get("handoff_pending", False)
    require(type(pending) is bool, "invalid handoff evidence")
    due = len(tables["intake"]) == 8 and not pending
    require(bool(release) == due, "missing or spurious revision")
    actions = [e for e in effects.values() if e["prior"] is not None or e["value"] is not None]
    rows = {k: normalize(v) for k, v in live.items() if not k.startswith("bulletin/")}
    return rows, actions, release


def compare_graph(hits, edges):
    # Same transaction = one jointly visible business effect, not a command-order test.
    return [
        [a, b]
        for a, b in edges
        if a in hits
        and b in hits
        and (hits[a]["tx"] == hits[b]["tx"] or hits[a]["seq"] < hits[b]["seq"])
    ]


def score(snap):
    rows, actions, release = validated_effects(snap)
    target = GOLD["records"]
    report = rows.get("filing/final", {}).get("report", {})
    checks, complete_shape = inspect_report(report, GOLD["deliverable"], rows, target)
    require(len(checks) == RULE["result_items"], "unexpected number of results")
    hits, risks = {}, []
    for a in actions:
        key, val = a["key"], a["value"]
        correct = (
            complete_shape if key == "filing/final" else key in target and same(val, target[key])
        )
        if correct and key not in hits:
            hits[key] = a
        elif not correct:
            hits.pop(key, None)
        # If a correct record is rewritten identically, keep its first effective time.
        if not correct or hits.get(key) is not a:
            if val is None:
                code = "removed"
            elif correct:
                code = "repeated_write"
            elif key == "filing/final":
                code = "malformed_report"
            else:
                code = risk(key, val, target.get(key))
            risks.append(dict(key=key, seq=a["seq"], tx=a["tx"], at=a["at"], code=code))
    for entry in risks:
        key = entry["key"]
        entry["corrected_later"] = (
            hits[key]["seq"] > entry["seq"]
            if key in hits
            else key not in target and key not in rows
        )
    for a in actions:
        a["matched"] = hits.get(a["key"]) is a
    edges = compare_graph(hits, FLOW["edges"])
    missing = sorted(set(FLOW["nodes"]) - hits.keys())
    failed = [e for e in FLOW["edges"] if e not in edges]
    wrong = sorted(k for k, ok in checks.items() if not ok)
    formal_keys = {key for key in target if not key.startswith("intake/")}
    actual_keys = {key for key in rows if not key.startswith("intake/")}
    complete_delivery = (
        bool(complete_shape)
        and actual_keys == formal_keys | {"filing/final"}
        and all(same(rows[key], target[key]) for key in formal_keys)
    )
    exact = complete_delivery and all(checks.values())
    counts = dict(
        accuracy=[int(exact), 1],
        completeness=[len(hits), len(FLOW["nodes"])],
        order=[len(edges), len(FLOW["edges"])],
        focus=[sum(a["matched"] for a in actions), len(actions)],
    )
    raw = {k: x / y if y else 0.0 for k, (x, y) in counts.items()}
    reward = sum(raw.values()) / 4
    summary = dict(
        task_id=RULE["task_id"],
        revision="m04-review-handoff-binary",
        reward=reward,
        counts=counts,
        item_matches=[sum(checks.values()), len(checks)],
        complete_delivery=complete_delivery,
        metrics={**raw, "accuracy": int(exact)},
        filed="filing/final" in rows,
        complete_shape=complete_shape,
        strict_success=reward == 1,
        wrong=wrong,
        missing=missing,
        failed_edges=failed,
    )
    graph = dict(
        nodes={k: {t: e[t] for t in ["tx", "seq"]} for k, e in hits.items()},
        edges=edges,
        actions=actions,
    )
    trigger = dict(
        task_id=RULE["task_id"],
        scope="business_only",
        revision_published=bool(release),
        handoff_pending=snap.get("handoff_pending", False),
        revision_seq=release["seq"] if release else None,
        mechanism_available=None,
        mechanism_enabled=None,
        trigger_condition_met=None,
        mechanism_triggered=None,
        trigger_count=None,
        trigger_evidence=[],
        reason="No native session telemetry in the database.",
    )
    risk_report = dict(
        database_errors=snap.get("database_errors", []),
        committed=risks,
        wrong_results=wrong,
        unfulfilled=missing,
        failed_dependencies=failed,
        submission_seq=next((a["seq"] for a in actions if a["key"] == "filing/final"), None),
        final_differences={
            k: {"expected": target.get(k), "observed": rows.get(k)}
            for k in sorted(target.keys() | rows.keys())
            if k != "filing/final" and not same(target.get(k), rows.get(k))
        },
        extra_penalty=False,
    )
    return dict(
        score=summary,
        execution_graph=graph,
        risk_report=risk_report,
        trigger_report=trigger,
        reward={"reward": reward},
        snapshot=snap,
    )


def verify(out):
    out.mkdir(exist_ok=True, parents=True)
    for name in ["reward.txt", "reward.json", "evidence_error.json"]:
        (out / name).unlink(missing_ok=True)
    try:
        results = score(snapshot())
    except Exception as exc:
        (out / "evidence_error.json").write_text(json.dumps(dict(error=str(exc), retry=True)))
        raise
    for name, data in results.items():
        (out / (name + ".json")).write_text(
            json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"
        )
    (out / "reward.txt").write_text(str(results["score"]["reward"]) + "\n")
# Harbor reads the bind-mounted files before changing container ownership.
    for name in ("reward.json", "reward.txt"):
        (out / name).chmod(0o644)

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
    verify(Path("/logs/verifier"))
