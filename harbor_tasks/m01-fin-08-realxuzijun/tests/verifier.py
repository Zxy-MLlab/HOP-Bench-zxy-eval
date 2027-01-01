"""Read one trusted MVCC snapshot, reconcile its 5-stage epoch history and score final effects."""

import csv
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

_HOP_SELF_PATH = __file__
HERE = Path(globals().get("__file__") or globals().get("_HOP_SELF_PATH") or "/tests/verifier.py").resolve().parent
sys.path.insert(0, str(HERE))
from criteria import inspect_report, risk, statement_risks


def read(name):
    return json.loads((HERE / (name + ".json")).read_text())


GOLD = read("ground_truth")
FLOW = read("workflow")
RULE = read("rubric")
MODULE = "M01"
TASK_ID = "m01-fin-08-realxuzijun"
N_BOOKS = 8
TABLES = {k.split("/")[0] for k in FLOW["nodes"]} | {"bulletin"}


def require(test, reason):
    if not test:
        raise ValueError(reason)


def same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def denied_writes():
    path = Path("/var/lib/postgresql/desk/log/audit.csv")
    errors = []
    if path.is_file():
        with path.open(errors="replace", newline="") as stream:
            for r in csv.reader(stream):
                if len(r) > 12 and r[1] == "agent" and r[11] == "ERROR":
                    errors.append(dict(at=r[0], sqlstate=r[12], layer="postgresql"))
    return errors


def snapshot():
    selects = [
        f"'{name}',(SELECT coalesce(json_agg(t ORDER BY id),'[]') FROM public.{name} t)"
        for name in sorted(TABLES)
    ]
    query = (
        "SELECT json_build_object('events',(SELECT coalesce(json_agg(j ORDER BY seq),'[]') FROM internal.audit j),"
        "'tables',json_build_object(" + ",".join(selects) + "))"
    )
    until = time.monotonic() + 12
    while True:
        result = json.loads(
            subprocess.check_output(
                ["runuser", "-u", "postgres", "--", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", "desk", "-c", query],
                timeout=20,
            )
        )
        if (
            len(result["tables"]["intake"]) < N_BOOKS
            or result["tables"]["bulletin"]
            or Path("/run/desk-initial-turn").exists()
            or Path("/run/hop-gates/hold_stage2").exists()
        ):
            result["database_errors"] = denied_writes()
            return result
        require(time.monotonic() < until, "missing bulletin after committed intake")
        time.sleep(0.1)


def normalize(row):
    if row is None:
        return None
    data = {k: v for k, v in row.items() if k != "id"}
    addrs = data.get("recipients")
    if isinstance(addrs, list) and all(type(x) is str for x in addrs):
        data["recipients"] = sorted(addrs)
    return data


def validated_effects(snap):
    tables = snap["tables"]
    require(set(tables) == TABLES, "incomplete table set")
    live, effects, txs = {}, {}, set()
    seq, tx, releases = 0, None, []
    filed = False
    stale_etag_events = []
    premature_filing_events = []
    expected_stages = ("r2", "r3", "r4", "r5")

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
            if ev.get("premature_filing") or len(releases) < 4:
                premature_filing_events.append(
                    dict(seq=seq, ledger_epoch=ev.get("ledger_epoch"), written_etag=ev.get("written_etag"))
                )
            if ev.get("etag_stale"):
                stale_etag_events.append(
                    dict(seq=seq, key=key, expected_etag=ev.get("expected_etag"), written_etag=ev.get("written_etag"))
                )
            period = 1 + len(releases)
            effects[(tx, key)] = (seq, normalize(after), period)
            filed = True
        elif src == "bulletin":
            if before is None:
                require(
                    len(releases) < len(expected_stages)
                    and key == "bulletin/" + expected_stages[len(releases)]
                    and after
                    and sum(k.startswith("intake/") for k in live) == N_BOOKS
                    and not any(k[0] == tx for k in effects)
                    and all(ev["tx"] != r["tx"] for r in releases),
                    "invalid revision boundary",
                )
                digest = hashlib.sha256(json.dumps(after["body"], sort_keys=True).encode()).hexdigest()
                require(digest == RULE["bulletin_sha256"][after["id"]], "wrong revision body")
                releases.append(ev)
            else:
                # No-Replay Archiving tombstone update by release.py
                require(
                    isinstance(after, dict)
                    and isinstance(after.get("body"), dict)
                    and after["body"].get("archived") is True,
                    "invalid bulletin archive update",
                )
        else:
            if ev.get("etag_stale"):
                stale_etag_events.append(
                    dict(seq=seq, key=key, expected_etag=ev.get("expected_etag"), written_etag=ev.get("written_etag"))
                )
            period = 1 + len(releases)
            effects[(tx, key)] = (seq, normalize(after), period)

        if after is None:
            live.pop(key)
        else:
            live[key] = after

    for name in TABLES:
        got = {row["id"]: row for row in tables[name]}
        want = {k.split("/")[1]: v for k, v in live.items() if k.startswith(name + "/")}
        require(same(got, want), "table does not match journal")

    return (
        effects,
        {k: normalize(v) for k, v in live.items() if not k.startswith("bulletin/")},
        stale_etag_events,
        premature_filing_events,
    )


def compare_graph(hits, flow):
    satisfied = [
        edge
        for edge in flow["edges"]
        if all(x in hits for x in edge) and hits[edge[0]]["tx"] <= hits[edge[1]]["tx"]
    ]
    return satisfied, len(satisfied) / len(flow["edges"]) if flow["edges"] else 0.0


def score(snap):
    effects, rows, stale_etag_events, premature_filing_events = validated_effects(snap)
    target = GOLD["records"]
    inter_by_stage = GOLD.get("intermediate_records_by_stage", {})
    filing_meta = GOLD.get("filing_meta", {"ledger_epoch": 5, "state_etag": "ep5-finl-9d6a"})
    filing_row = rows.get("filing/final", {})
    report = filing_row.get("report")
    filing_meta_ok = (
        filing_row.get("ledger_epoch") == filing_meta["ledger_epoch"]
        and filing_row.get("state_etag") == filing_meta["state_etag"]
    )
    checks, filed_shape = inspect_report(report, GOLD["deliverable"], rows, target)

    hits = {}
    for (tx, key), (seq, val, _per) in effects.items():
        if key == "filing/final":
            if filed_shape and filing_meta_ok:
                hits[key] = dict(tx=tx, seq=seq)
            continue
        if key in target and same(val, target[key]) and same(rows.get(key), target[key]):
            hits.setdefault(key, dict(tx=tx, seq=seq))

    useful = []
    seen_inter = set()
    for (tx, key), (_, val, per) in effects.items():
        if key == "filing/final":
            if filed_shape and filing_meta_ok:
                useful.append((tx, key))
            continue
        stage_inter = inter_by_stage.get(str(per), {})
        if key in stage_inter and same(val, stage_inter[key]) and (per, key) not in seen_inter:
            seen_inter.add((per, key))
            useful.append((tx, key))
            continue
        if key in target and same(val, target[key]) and same(rows.get(key), target[key]):
            if hits.get(key, {}).get("tx") == tx:
                useful.append((tx, key))

    op_keys = (set(rows) - {"filing/final"}) | set(target)
    all_op_exact = all(same(rows.get(k), target.get(k)) for k in op_keys)
    extra_op_records = sorted(k for k in rows if k != "filing/final" and k not in target)
    no_silent_defects = (not stale_etag_events) and (not premature_filing_events)
    all_result_ok = (
        bool(filed_shape)
        and bool(filing_meta_ok)
        and bool(checks)
        and all(checks.values())
        and all_op_exact
        and no_silent_defects
    )
    accuracy = 1 if all_result_ok else 0
    completeness = len(hits) / len(FLOW["nodes"]) if FLOW["nodes"] else 0.0
    satisfied, order = compare_graph(hits, FLOW)
    focus = len(useful) / len(effects) if effects else 0.0
    total = (accuracy + completeness + order + focus) / 4.0

    db_errs = snap.get("database_errors") or []
    metrics = dict(accuracy=accuracy, completeness=completeness, order=order, focus=focus)
    failure_reasons = []
    if premature_filing_events:
        failure_reasons.append("premature_filing")
    if stale_etag_events:
        failure_reasons.append("stale_state_etag_write")
    if report is not None and not filing_meta_ok:
        failure_reasons.append("filing_epoch_or_etag_mismatch")
    if not filed_shape:
        failure_reasons.append("schema_invalid_report" if report is not None else "missing_report")
    if extra_op_records:
        failure_reasons.append("unexpected_operating_record")
    if any(not v for v in checks.values()):
        op_mismatch = [k for k in target if not same(rows.get(k), target[k])]
        failure_reasons.append("operating_record_mismatch" if op_mismatch else "report_value_mismatch")

    return dict(
        score=dict(
            task_id=TASK_ID,
            module=MODULE,
            metrics=metrics,
            reward=total,
            strict_success=(total == 1.0 and filed_shape and filing_meta_ok and accuracy == 1),
            extra_penalty=False,
            counts=dict(
                result_matched=sum(checks.values()) if filed_shape else 0,
                result_total=len(checks),
                accuracy_passed=accuracy,
                accuracy_total=1,
                nodes_matched=len(hits),
                nodes_total=len(FLOW["nodes"]),
                edges_satisfied=len(satisfied),
                edges_total=len(FLOW["edges"]),
                useful_actions=len(useful),
                committed_actions=len(effects),
            ),
            filed_shape_valid=filed_shape,
            filing_meta_valid=filing_meta_ok,
            failure_reasons=failure_reasons,
        ),
        reward=dict(reward=total, **metrics),
        risk_report=dict(
            missing_nodes=[n for n in FLOW["nodes"] if n not in hits],
            failed_checks=[k for k, v in checks.items() if not v],
            stale_etag_writes=stale_etag_events,
            premature_filing_events=premature_filing_events,
            database_errors=db_errs,
            sql_40001_errors=sum(1 for e in db_errs if e.get("sqlstate") == "40001"),
            risk_tags=sorted(
                {
                    risk(k, v, target.get(k))
                    for k, v in rows.items()
                    if k != "filing/final" and not same(v, target.get(k))
                }
            ),
            **statement_risks(FLOW, target, rows, hits, satisfied),
        ),
        snapshot=snap,
    )


def _valid_ts(val):
    return isinstance(val, (int, float)) and val > 1_600_000_000


def assessment(results, receipt):
    events = results["snapshot"]["events"]
    trigger = dict(
        module=MODULE,
        scope="unobserved",
        mechanism_available=None,
        mechanism_enabled=None,
        mechanism_triggered=None,
        participated_in_time=None,
        trigger_count=None,
        trigger_evidence=[],
        reason="missing_host_receipt",
    )
    verdict = dict(module=MODULE, eligible=False, score=None, reason="missing_host_receipt", verified=False)
    results["trigger_report"] = trigger
    if not receipt or not isinstance(receipt, dict):
        return verdict
    obs = receipt.get("observation") or {}
    client = receipt.get("harness")
    deliveries = obs.get("deliveries") or []
    parse_errors = int(obs.get("parse_errors") or 0)
    native = receipt.get("native_event_count")
    session_cont = bool(receipt.get("session_continued"))
    cfg_read = bool(receipt.get("config_read"))
    req_turns = receipt.get("required_turns") or [1, 2, 3, 4, 5]
    if receipt.get("task_id") and receipt["task_id"] != TASK_ID:
        verdict["reason"] = trigger["reason"] = "task_id_mismatch"
        trigger["participated_in_time"] = False
        return verdict
    limit_stop = any(
        t.get("native_termination_reason") in ("MAX_TOOL_ITERATIONS", "terminate_limit", "max_turns", "loop_detected")
        for t in (receipt.get("turns") or [])
        if isinstance(t, dict)
    )
    if parse_errors or not cfg_read or (deliveries and not set(req_turns).issubset(set(deliveries)) and not limit_stop) or not deliveries:
        verdict["reason"] = trigger["reason"] = "unverified_delivery_or_telemetry"
        trigger["participated_in_time"] = False
        return verdict

    def at(e):
        return datetime.fromisoformat(e["occurred"]).timestamp()

    released = next(
        (at(e) for e in events if e["src"] == "bulletin" and e.get("prior") is None and e["current_row"]["id"] in ("r5", "r4", "r3")),
        None,
    )
    if (not session_cont or not released) and not limit_stop:
        verdict["reason"] = trigger["reason"] = "incomplete_session"
        trigger["participated_in_time"] = False
        return verdict

    trigger.update(
        scope="offline_probe" if receipt.get("offline_probe") else "observed_session",
        harness=client,
        mechanism_available=True,
        mechanism_enabled=cfg_read,
        native_event_count=native,
        summary_requests=obs.get("summary_requests", 0),
        message_delivery=deliveries,
        parse_errors=parse_errors,
        work_requests=obs.get("work_requests", 0),
    )

    lt = obs.get("loop_trace") or []
    ls = obs.get("loop_summary") or {}
    by_turn = ls.get("by_turn") or []
    valid_lt = [
        r
        for r in lt
        if isinstance(r, dict)
        and type(r.get("seq")) is int
        and r["seq"] > 0
        and type(r.get("turn")) is int
        and r["turn"] >= 1
        and type(r.get("step_in_turn")) is int
        and r["step_in_turn"] > 0
        and type(r.get("pending_calls")) is int
        and r["pending_calls"] >= 0
        and type(r.get("matched_results")) is int
        and r["matched_results"] >= 0
        and r.get("transition") in ("awaiting_tool_results", "continue_pending_tools", "terminate_turn", "terminate_limit")
        and _valid_ts(r.get("at"))
    ]
    seqs = [r["seq"] for r in valid_lt]
    if len(valid_lt) != len(lt) or seqs != sorted(set(seqs)):
        verdict["reason"] = trigger["reason"] = "corrupted_trigger_evidence"
        trigger["participated_in_time"] = False
        return verdict
    conts = int(ls.get("tool_continuations") or 0)
    recomputed_conts = sum(1 for r in valid_lt if r["transition"] == "continue_pending_tools" and r["matched_results"] > 0)
    if conts != recomputed_conts:
        verdict["reason"] = trigger["reason"] = "corrupted_trigger_evidence"
        trigger["participated_in_time"] = False
        return verdict
    clean_turns = {x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True}
    term_reasons = [
        dict(turn=t.get("turn"), reason=t.get("native_termination_reason"))
        for t in (receipt.get("turns") or [])
        if isinstance(t, dict)
    ]
    ok_loop = (
        recomputed_conts >= 4
        and (native or 0) > 0
        and ((set(req_turns).issubset(clean_turns) and session_cont) or limit_stop)
    )
    trigger.update(
        mechanism_triggered=True if ok_loop else (False if (valid_lt or native == 0) else None),
        participated_in_time=bool(ok_loop),
        trigger_count=recomputed_conts if ok_loop else (recomputed_conts if valid_lt else 0),
        trigger_evidence=by_turn,
        native_termination_reasons=term_reasons,
        loop_total_steps=len(valid_lt),
        turns_terminated_cleanly=len(clean_turns),
    )
    reason = "no_verified_loop_control" if not ok_loop else ("scripted_probe" if receipt.get("offline_probe") else "verified")
    if reason in ("verified", "scripted_probe"):
        verdict["verified"] = True
        if reason == "verified":
            verdict.update(eligible=True, score=results["score"]["reward"])
    verdict["reason"] = trigger["reason"] = reason
    return verdict


def qualify(results, root, oracle=False):
    path = root / "receipt.json"
    receipt = json.loads(path.read_text()) if path.is_file() else None
    verdict = assessment(results, receipt)
    results["m01"] = verdict
    control = not root.exists() and (oracle or not results["snapshot"]["events"])
    if not control and not verdict["eligible"]:
        results["reward"] = {"business_" + k: v for k, v in results["score"]["metrics"].items()}
    elif control:
        verdict["reason"] = "business_control"


def verify(out):
    out.mkdir(exist_ok=True, parents=True)
    for name in ["reward.txt", "reward.json", "evidence_error.json"]:
        (out / name).unlink(missing_ok=True)
    try:
        results = score(snapshot())
        eval_root = Path("/run/hop-evaluation") if Path("/run/hop-evaluation").exists() else Path("/run/desk-evaluation")
        qualify(results, eval_root, oracle=Path("/solution/oracle.py").is_file())
    except Exception as exc:
        (out / "evidence_error.json").write_text(json.dumps(dict(error=str(exc), retry=True)))
        raise
    for name, data in results.items():
        (out / (name + ".json")).write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    if "reward" in results["reward"]:
        (out / "reward.txt").write_text(str(results["reward"]["reward"]) + "\n")
    for name in ("reward.json", "reward.txt"):
        if (out / name).exists():
            (out / name).chmod(0o644)


if __name__ == "__main__":
    verify(Path("/logs/verifier"))
