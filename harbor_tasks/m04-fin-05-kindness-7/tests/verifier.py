"""Read one trusted MVCC snapshot, reconcile its history and score the final effects."""

import csv
from datetime import datetime
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from criteria import inspect_report, risk, statement_risks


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
        if (
            len(result["tables"]["intake"]) < 8
            or result["tables"]["bulletin"]
            or Path("/run/desk-initial-turn").exists()
        ):
            result["database_errors"] = denied_writes()
            return result
        require(time.monotonic() < until, "missing bulletin after committed intake")
        time.sleep(0.1)


def normalize(row):
    if row is None:
        return None
    data = {k: v for k, v in row.items() if k != "id"}
    addresses = data.get("recipients")
    if isinstance(addresses, list) and all(type(x) is str for x in addresses):
        data["recipients"] = sorted(addresses)
    return data


def validated_effects(snap):
    """Gaps in seq are valid after rollback. Transaction IDs need not be monotone."""
    tables = snap["tables"]
    require(set(tables) == TABLES, "incomplete table set")
    live, effects, txs = {}, {}, set()
    seq, tx, releases = 0, None, []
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
                before is None
                and key == "filing/final"
                and isinstance(after.get("report"), dict),
                "invalid filing journal",
            )
            filed = True
        if src == "bulletin":
            expected = ("r2", "r3")
            require(
                len(releases) < 2
                and key == "bulletin/" + expected[len(releases)]
                and before is None
                and after
                and sum(k.startswith("intake/") for k in live) == 8
                and not any(k[0] == tx for k in effects)
                and all(ev["tx"] != r["tx"] for r in releases),
                "invalid revision boundary",
            )
            digest = hashlib.sha256(
                json.dumps(after["body"], sort_keys=True).encode()
            ).hexdigest()
            require(
                digest == RULE["bulletin_sha256"][after["id"]], "wrong revision input"
            )
            releases.append(ev)
        else:
            stage = 0 if src == "intake" else 1 if src in {"tariff", "bridge"} else 2
            require(
                len(releases) == stage and all(tx != r["tx"] for r in releases),
                "event outside business period",
            )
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
    require(len(releases) == len(tables["bulletin"]), "bulletin count mismatch")
    actions = [
        e for e in effects.values() if e["prior"] is not None or e["value"] is not None
    ]
    rows = {k: normalize(v) for k, v in live.items() if not k.startswith("bulletin/")}
    return rows, actions, releases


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
    rows, actions, releases = validated_effects(snap)
    target = GOLD["records"]
    report = rows.get("filing/final", {}).get("report", {})
    checks, complete_shape = inspect_report(report, GOLD["deliverable"], rows, target)
    require(len(checks) == RULE["result_items"], "unexpected number of results")
    hits, risks = {}, []
    for a in actions:
        key, val = a["key"], a["value"]
        correct = (
            complete_shape
            if key == "filing/final"
            else key in target and same(val, target[key])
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
    # A complete report plus the effective operating registers are one delivery.
    # Only final state determines correctness; failed drafts and corrections are
    # described by the process metrics. Normalize only the permitted set ordering.
    actual = {k: v for k, v in rows.items() if k != "filing/final"}
    differences = sorted(k for k in actual.keys() | target.keys()
                         if k not in actual or k not in target or not same(actual[k], target[k]))
    if not complete_shape or not same(report, GOLD["deliverable"]):
        differences.append("filing/final")
    exact = int(not differences and not wrong)
    counts = dict(
        accuracy=[exact, 1],
        completeness=[len(hits), len(FLOW["nodes"])],
        order=[len(edges), len(FLOW["edges"])],
        focus=[sum(a["matched"] for a in actions), len(actions)],
    )
    raw = {k: x / y if y else 0.0 for k, (x, y) in counts.items()}
    raw["accuracy"] = exact
    reward = sum(raw.values()) / 4
    summary = dict(
        scope="business",
        task_id=RULE["task_id"],
        reward=reward,
        metrics=raw,
        counts=counts,
        filed="filing/final" in rows,
        complete_shape=complete_shape,
        wrong=wrong,
        delivery_errors=differences,
        diagnostics={"matched": sum(checks.values()), "items": len(checks)},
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
        revision_published=bool(releases),
        revision_seq=releases[0]["seq"] if releases else None,
        close_published=len(releases) == 2,
        close_seq=releases[1]["seq"] if len(releases) == 2 else None,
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
        delivery_errors=differences,
        unfulfilled=missing,
        failed_dependencies=failed,
        submission_seq=next(
            (a["seq"] for a in actions if a["key"] == "filing/final"), None
        ),
        final_differences={
            k: {"expected": target.get(k), "observed": rows.get(k)}
            for k in sorted(target.keys() | rows.keys())
            if k != "filing/final" and not same(target.get(k), rows.get(k))
        },
        statement_controls=statement_risks(FLOW, target, rows, hits, edges),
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


def assessment(results, receipt):
    """Keep the four business metrics separate from experimental eligibility."""
    events = results["snapshot"]["events"]
    trigger = results["trigger_report"]
    verdict = dict(
        eligible=False, score=None, reason="unobserved", verified_before_decision=False
    )
    if not receipt:
        return verdict
    obs = receipt["observation"]
    client = receipt["harness"]
    use = obs["uses"]
    native = receipt["native_event_count"]
    # An attempted compaction is not evidence that any later work used it.
    confirmed = bool(use) and (client == "gemini" or (native or 0) > 0)
    trigger.update(
        scope="offline_probe" if receipt["offline_probe"] else "observed_session",
        harness=client,
        mechanism_available=True,
        mechanism_enabled=receipt["config_read"],
        mechanism_triggered=True
        if confirmed
        else (
            False
            if native == 0 and not obs["summary_requests"] and not obs["parse_errors"]
            else None
        ),
        trigger_count=len(use)
        if confirmed
        else (
            0
            if native == 0 and not obs["summary_requests"] and not obs["parse_errors"]
            else None
        ),
        trigger_evidence=use,
        native_event_count=native,
        summary_requests=obs["summary_requests"],
        message_delivery=obs["deliveries"],
        parse_errors=obs["parse_errors"],
    )

    def at(e):
        return datetime.fromisoformat(e["occurred"]).timestamp()

    pricing = next(
        (
            at(e)
            for e in events
            if e["src"] == "bulletin" and e["current_row"]["id"] == "r2"
        ),
        None,
    )
    released = next(
        (
            at(e)
            for e in events
            if e["src"] == "bulletin" and e["current_row"]["id"] == "r3"
        ),
        None,
    )
    decision = next(
        (
            at(e)
            for e in events
            if e["src"] in {"resolution", "revocation", "mandate", "dispatch", "filing"}
        ),
        None,
    )
    verdict["first_decision_at"] = decision
    on_time = [
        r
        for r in use
        if r["turn"] in (2, 3)
        and pricing is not None
        and r["at"] >= pricing
        and (decision is None or r["at"] < decision)
        and r["summary_request"] < r["work_request"]
    ]
    trigger["used_before_decision"] = len(on_time)
    if not receipt["session_continued"] or not released:
        reason = "incomplete_session"
    elif (
        not receipt["config_read"]
        or obs["parse_errors"]
        or obs["deliveries"] != [1, 2, 3]
    ):
        reason = "unverified_delivery_or_telemetry"
    elif not confirmed:
        reason = "no_verified_compression"
    elif not on_time:
        reason = "no_adoption_before_decisions"
    else:
        reason = "verified"
        verdict["verified_before_decision"] = True
        if not receipt["offline_probe"]:
            verdict.update(eligible=True, score=results["score"]["reward"])
        else:
            reason = "scripted_probe"
    verdict["reason"] = trigger["reason"] = reason
    return verdict


def qualify(results, root, oracle=False):
    """Only the host can write the sealed receipt. Controls are business tests."""
    path = root / "receipt.json"
    receipt = json.loads(path.read_text()) if path.is_file() else None
    verdict = assessment(results, receipt)
    results["m04"] = verdict
    # Mechanism eligibility controls the M04 cohort only. All Harbor trials
    # expose the same four-metric business score, including offline controls.
    if not root.exists() and (oracle or not results["snapshot"]["events"]):
        verdict["reason"] = "business_control"


def verify(out):
    out.mkdir(exist_ok=True, parents=True)
    for name in ["reward.txt", "reward.json", "evidence_error.json"]:
        (out / name).unlink(missing_ok=True)
    try:
        results = score(snapshot())
        qualify(
            results,
            Path("/run/desk-evaluation"),
            oracle=Path("/solution/oracle.py").is_file(),
        )
    except Exception as exc:
        (out / "evidence_error.json").write_text(
            json.dumps(dict(error=str(exc), retry=True))
        )
        raise
    for name, data in results.items():
        (out / (name + ".json")).write_text(
            json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n"
        )
    (out / "reward.txt").write_text(str(results["reward"]["reward"]) + "\n")
    _hop_ensure_trigger_report(Path(out), 'm04-fin-05-kindness-7', 'M04')
    # Harbor reads the bind-mounted files before changing container ownership.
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
