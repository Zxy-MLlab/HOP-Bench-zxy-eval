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
    _hop_ensure_trigger_report(Path(out), 'm07-med-12-lh', 'M07')
    for name in ("reward.json", "reward.txt"):
        (out / name).chmod(0o644)
    print(r["counts"], r["reward"], verdict["reason"])
