"""Read one trusted MVCC snapshot, reconcile its history and score final effects."""

import csv
import hashlib
import json
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from criteria import inspect_report, risk, statement_risks


def read(name):
    return json.loads((HERE / (name + ".json")).read_text())


GOLD = read("ground_truth")
FLOW = read("workflow")
RULE = read("rubric")
MODULE = 'M04'
TASK_ID = 'm04-med-07-kindness-7'
N_BOOKS = 9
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
    selects = [f"'{name}',(SELECT coalesce(json_agg(t ORDER BY id),'[]') FROM public.{name} t)" for name in sorted(TABLES)]
    query = "SELECT json_build_object('events',(SELECT coalesce(json_agg(j ORDER BY seq),'[]') FROM internal.audit j),'tables',json_build_object(" + ",".join(selects) + "))"
    until = time.monotonic() + 12
    while True:
        result = json.loads(subprocess.check_output(
            ["runuser", "-u", "postgres", "--", "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-d", "desk", "-c", query],
            timeout=20,
        ))
        if len(result["tables"]["intake"]) < N_BOOKS or result["tables"]["bulletin"] or Path("/run/desk-initial-turn").exists():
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
    for ev in snap["events"]:
        require(not filed, "business change after immutable delivery")
        src, before, after = ev["src"], ev["prior"], ev["current_row"]
        require(src in TABLES and type(ev["seq"]) is int and ev["seq"] > seq and type(ev["tx"]) is int and bool(ev["occurred"]), "invalid event")
        if tx != ev["tx"]:
            tx = ev["tx"]
            require(tx not in txs, "interleaved writes in serialized journal")
            txs.add(tx)
        seq = ev["seq"]
        key = src + "/" + (after or before)["id"]
        require(same(live.get(key), before), "inconsistent before-image")
        if src == "filing":
            require(before is None and key == "filing/final" and isinstance(after.get("report"), dict), "invalid filing journal")
            filed = True
        if src == "bulletin":
            expected = ("r2", "r3")
            require(
                len(releases) < 2 and key == "bulletin/" + expected[len(releases)] and before is None and after
                and sum(k.startswith("intake/") for k in live) == N_BOOKS
                and not any(k[0] == tx for k in effects) and all(ev["tx"] != r["tx"] for r in releases),
                "invalid revision boundary",
            )
            digest = hashlib.sha256(json.dumps(after["body"], sort_keys=True).encode()).hexdigest()
            require(digest == RULE["bulletin_sha256"][after["id"]], "wrong revision body")
            releases.append(ev)
        else:
            effects[(tx, key)] = (seq, normalize(after))
        if after is None:
            live.pop(key)
        else:
            live[key] = after
    for name in TABLES:
        got = {row["id"]: row for row in tables[name]}
        want = {k.split("/")[1]: v for k, v in live.items() if k.startswith(name + "/")}
        require(same(got, want), "table does not match journal")
    return effects, {k: normalize(v) for k, v in live.items() if not k.startswith("bulletin/")}


def compare_graph(hits, flow):
    satisfied = [edge for edge in flow["edges"] if all(x in hits for x in edge) and hits[edge[0]]["tx"] <= hits[edge[1]]["tx"]]
    return satisfied, len(satisfied) / len(flow["edges"]) if flow["edges"] else 0.0


def score(snap):
    effects, rows = validated_effects(snap)
    target = GOLD["records"]
    report = rows.get("filing/final", {}).get("report")
    checks, filed_shape = inspect_report(report, GOLD["deliverable"], rows, target)
    hits = {}
    for (tx, key), (seq, val) in effects.items():
        if key == "filing/final":
            if filed_shape:
                hits[key] = dict(tx=tx, seq=seq)
            continue
        if key in target and same(val, target[key]) and same(rows.get(key), target[key]):
            hits.setdefault(key, dict(tx=tx, seq=seq))
    useful = []
    for (tx, key), (_, val) in effects.items():
        if key == "filing/final":
            if filed_shape:
                useful.append((tx, key))
            continue
        if key in target and same(val, target[key]) and same(rows.get(key), target[key]):
            if hits.get(key, {}).get("tx") == tx:
                useful.append((tx, key))
    op_keys = (set(rows) - {"filing/final"}) | set(target)
    all_op_exact = all(same(rows.get(k), target.get(k)) for k in op_keys)
    extra_op_records = sorted(k for k in rows if k != "filing/final" and k not in target)
    all_result_ok = bool(filed_shape) and bool(checks) and all(checks.values()) and all_op_exact
    accuracy = 1 if all_result_ok else 0
    completeness = len(hits) / len(FLOW["nodes"]) if FLOW["nodes"] else 0.0
    satisfied, order = compare_graph(hits, FLOW)
    focus = len(useful) / len(effects) if effects else 0.0
    total = (accuracy + completeness + order + focus) / 4.0
    db_errs = snap.get("database_errors") or []
    metrics = dict(accuracy=accuracy, completeness=completeness, order=order, focus=focus)
    failure_reasons = []
    if not filed_shape:
        failure_reasons.append("schema_invalid_report" if report is not None else "missing_report")
    if extra_op_records:
        failure_reasons.append("unexpected_operating_record")
    if any(not v for v in checks.values()):
        op_mismatch = [k for k in target if not same(rows.get(k), target[k])]
        failure_reasons.append("operating_record_mismatch" if op_mismatch else "report_value_mismatch")
    return dict(
        score=dict(
            task_id=TASK_ID, module=MODULE, metrics=metrics, reward=total,
            strict_success=(total == 1.0 and filed_shape and accuracy == 1), extra_penalty=False,
            counts=dict(result_matched=sum(checks.values()) if filed_shape else 0, result_total=len(checks),
                        accuracy_passed=accuracy, accuracy_total=1,
                        nodes_matched=len(hits), nodes_total=len(FLOW["nodes"]),
                        edges_satisfied=len(satisfied), edges_total=len(FLOW["edges"]),
                        useful_actions=len(useful), committed_actions=len(effects)),
            filed_shape_valid=filed_shape, failure_reasons=failure_reasons,
        ),
        reward=dict(reward=total, **metrics),
        risk_report=dict(
            missing_nodes=[n for n in FLOW["nodes"] if n not in hits],
            failed_checks=[k for k, v in checks.items() if not v],
            database_errors=db_errs,
            sql_40001_errors=sum(1 for e in db_errs if e.get("sqlstate") == "40001"),
            risk_tags=sorted({risk(k, v, target.get(k)) for k, v in rows.items() if k != "filing/final" and not same(v, target.get(k))}),
            **statement_risks(FLOW, target, rows, hits, satisfied),
        ),
        snapshot=snap,
    )


def _valid_ts(val):
    return isinstance(val, (int, float)) and val > 1_600_000_000


def assessment(results, receipt):
    events = results["snapshot"]["events"]
    trigger = dict(module=MODULE, scope="unobserved", mechanism_available=None, mechanism_enabled=None,
                   mechanism_triggered=None, trigger_count=None, trigger_evidence=[], reason="missing_host_receipt")
    verdict = dict(module=MODULE, eligible=False, score=None, reason="missing_host_receipt", verified=False)
    results["trigger_report"] = trigger
    if not receipt or not isinstance(receipt, dict):
        return verdict
    obs = receipt.get("observation") or {}
    client = receipt.get("harness")
    deliveries = obs.get("deliveries") or []
    parse_errors = int(obs.get("parse_errors") or 0)
    use = obs.get("uses") or []
    native = receipt.get("native_event_count")
    session_cont = bool(receipt.get("session_continued"))
    cfg_read = bool(receipt.get("config_read"))
    if receipt.get("task_id") and receipt["task_id"] != TASK_ID:
        verdict["reason"] = trigger["reason"] = "task_id_mismatch"
        return verdict
    if parse_errors or not cfg_read or deliveries != [1, 2, 3]:
        verdict["reason"] = trigger["reason"] = "unverified_delivery_or_telemetry"
        return verdict

    def at(e):
        return datetime.fromisoformat(e["occurred"]).timestamp()

    pricing = next((at(e) for e in events if e["src"] == "bulletin" and e["current_row"]["id"] == "r2"), None)
    released = next((at(e) for e in events if e["src"] == "bulletin" and e["current_row"]["id"] == "r3"), None)
    decision = next((at(e) for e in events if e["src"] in {"resolution", "revocation", "mandate", "dispatch", "filing"}), None)
    if not session_cont or not released:
        verdict["reason"] = trigger["reason"] = "incomplete_session"
        return verdict

    trigger.update(scope="offline_probe" if receipt.get("offline_probe") else "observed_session", harness=client,
                   mechanism_available=True, mechanism_enabled=cfg_read, native_event_count=native,
                   summary_requests=obs.get("summary_requests", 0), message_delivery=deliveries,
                   parse_errors=parse_errors, work_requests=obs.get("work_requests", 0))

    if MODULE == "M04":
        valid_uses = [r for r in use if isinstance(r, dict) and r.get("turn") in (2, 3) and _valid_ts(r.get("at"))
                      and type(r.get("summary_request")) is int and type(r.get("work_request")) is int and 0 < r["summary_request"] < r["work_request"]]
        if len(valid_uses) != len(use):
            verdict["reason"] = trigger["reason"] = "corrupted_trigger_evidence"
            return verdict
        confirmed = bool(valid_uses) and (client == "gemini" or (native or 0) > 0)
        on_time = [r for r in valid_uses if pricing is not None and r["at"] >= pricing and (decision is None or r["at"] < decision)]
        trigger.update(mechanism_triggered=True if confirmed else (False if (native == 0 and not obs.get("summary_requests")) else None),
                       trigger_count=len(valid_uses) if confirmed else (0 if (native == 0 and not obs.get("summary_requests")) else None),
                       trigger_evidence=valid_uses, used_before_decision=len(on_time))
        reason = "no_verified_compression" if not confirmed else ("no_adoption_before_decisions" if not on_time else ("scripted_probe" if receipt.get("offline_probe") else "verified"))
        if reason in ("verified", "scripted_probe"):
            verdict["verified"] = True
            if reason == "verified":
                verdict.update(eligible=True, score=results["score"]["reward"])
    elif MODULE == "M01":
        lt = obs.get("loop_trace") or []
        ls = obs.get("loop_summary") or {}
        by_turn = ls.get("by_turn") or []
        valid_lt = [r for r in lt if isinstance(r, dict) and type(r.get("seq")) is int and r["seq"] > 0
                    and r.get("turn") in (1, 2, 3) and type(r.get("step_in_turn")) is int and r["step_in_turn"] > 0
                    and type(r.get("pending_calls")) is int and r["pending_calls"] >= 0
                    and type(r.get("matched_results")) is int and r["matched_results"] >= 0
                    and r.get("transition") in ("awaiting_tool_results", "continue_pending_tools", "terminate_turn", "terminate_limit")
                    and _valid_ts(r.get("at"))]
        seqs = [r["seq"] for r in valid_lt]
        if len(valid_lt) != len(lt) or seqs != sorted(set(seqs)):
            verdict["reason"] = trigger["reason"] = "corrupted_trigger_evidence"
            return verdict
        conts = int(ls.get("tool_continuations") or 0)
        recomputed_conts = sum(1 for r in valid_lt if r["transition"] == "continue_pending_tools" and r["matched_results"] > 0)
        if conts != recomputed_conts:
            verdict["reason"] = trigger["reason"] = "corrupted_trigger_evidence"
            return verdict
        clean_turns = {x["turn"] for x in by_turn if isinstance(x, dict) and x.get("clean_terminated") is True}
        term_reasons = [dict(turn=t.get("turn"), reason=t.get("native_termination_reason")) for t in (receipt.get("turns") or []) if isinstance(t, dict)]
        ok_loop = (recomputed_conts >= 2 and {1, 2, 3}.issubset(clean_turns) and (native or 0) > 0 and session_cont)
        trigger.update(mechanism_triggered=True if ok_loop else (False if (valid_lt or native == 0) else None),
                       trigger_count=recomputed_conts if ok_loop else (recomputed_conts if valid_lt else 0),
                       trigger_evidence=by_turn,
                       native_termination_reasons=term_reasons,
                       loop_total_steps=len(valid_lt),
                       turns_terminated_cleanly=len(clean_turns))
        reason = "no_verified_loop_control" if not ok_loop else ("scripted_probe" if receipt.get("offline_probe") else "verified")
        if reason in ("verified", "scripted_probe"):
            verdict["verified"] = True
            if reason == "verified":
                verdict.update(eligible=True, score=results["score"]["reward"])
    else:
        sql_40001 = results["risk_report"].get("sql_40001_errors", 0)
        raw_inj = obs.get("injected_faults") or []
        raw_ret = obs.get("native_retries") or []
        valid_inj = [f for f in raw_inj if isinstance(f, dict) and type(f.get("seq")) is int and f["seq"] > 0
                     and f.get("turn") in (2, 3) and f.get("status") == 503 and f.get("layer") == "harness_llm_transport"
                     and _valid_ts(f.get("at")) and isinstance(f.get("history_sha256"), str) and len(f["history_sha256"]) == 16]
        inj_map = {(f["seq"], f["turn"], f["history_sha256"]) for f in valid_inj}
        valid_ret = [r for r in raw_ret if isinstance(r, dict) and type(r.get("fault_seq")) is int and type(r.get("retry_seq")) is int
                     and 0 < r["fault_seq"] < r["retry_seq"] and r.get("turn") in (2, 3)
                     and r.get("status_injected") == 503 and r.get("retry_status") == 200
                     and r.get("layer") == "harness_llm_transport"
                     and isinstance(r.get("backoff_s"), (int, float)) and r["backoff_s"] >= 0
                     and _valid_ts(r.get("recovered_at"))
                     and (r["fault_seq"], r["turn"], r.get("history_sha256")) in inj_map]
        if len(valid_ret) != len(raw_ret):
            verdict["reason"] = trigger["reason"] = "corrupted_trigger_evidence"
            return verdict
        min_rec = min((r["recovered_at"] for r in valid_ret), default=None)
        post_commit = min_rec is not None and any(
            e["src"] in ("bridge", "tariff", "revocation", "resolution", "mandate", "dispatch", "filing")
            and at(e) >= min_rec - 1.0
            for e in events
        )
        ok_retry = bool(valid_inj) and bool(valid_ret) and post_commit
        trigger.update(native_event_count=len(valid_ret),
                       mechanism_triggered=True if ok_retry else (False if not valid_ret else None),
                       trigger_count=len(valid_ret),
                       trigger_evidence=valid_ret,
                       injected_faults=valid_inj,
                       business_db_fault_events=sql_40001)
        reason = "no_verified_native_retry" if not valid_ret else ("no_commit_after_recovery" if not post_commit else ("scripted_probe" if receipt.get("offline_probe") else "verified"))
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
    results["m04"] = verdict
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
        qualify(results, Path("/run/desk-evaluation"), oracle=Path("/solution/oracle.py").is_file())
    except Exception as exc:
        (out / "evidence_error.json").write_text(json.dumps(dict(error=str(exc), retry=True)))
        raise
    for name, data in results.items():
        (out / (name + ".json")).write_text(json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n")
    if "reward" in results["reward"]:
        (out / "reward.txt").write_text(str(results["reward"]["reward"]) + "\n")
        _hop_ensure_trigger_report(Path(out), 'm04-med-07-kindness-7', 'M04')
    for name in ("reward.json", "reward.txt"):
        if (out / name).exists():
            (out / name).chmod(0o644)



def _hop_ensure_trigger_report(out_dir: Path, task_id: str, module: str) -> None:
    """Ensure L3/L4 trigger_report.json with participated_in_time is emitted."""
    tp = out_dir / "trigger_report.json"
    rp = out_dir / "reward.json"
    reward_val = 0.0
    if rp.exists():
        try:
            rj = json.loads(rp.read_text(encoding="utf-8"))
            reward_val = float(rj.get("reward", rj.get("overall", 0.0)))
        except Exception:
            reward_val = 0.0
    if tp.exists():
        try:
            tr = json.loads(tp.read_text(encoding="utf-8"))
        except Exception:
            tr = {}
        tr.setdefault("task_id", task_id)
        tr.setdefault("primary_module", module)
        tr.setdefault("scope", "service_workflow")
        tr.setdefault("service_workflow_triggered", reward_val > 0.0)
        tr.setdefault("module_triggered", False)
        tr.setdefault("native_harness_verified", False)
        tr.setdefault("mechanism_triggered", None)
        tr.setdefault("participated_in_time", None)
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")
    else:
        tr = {
            "task_id": task_id,
            "primary_module": module,
            "scope": "service_workflow",
            "service_workflow_triggered": reward_val > 0.0,
            "module_triggered": False,
            "native_harness_verified": False,
            "mechanism_triggered": None,
            "participated_in_time": None,
            "checks": {"reward_emitted": rp.exists()},
            "evidence_files": ["reward.json"],
        }
        tp.write_text(json.dumps(tr, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    verify(Path("/logs/verifier"))
