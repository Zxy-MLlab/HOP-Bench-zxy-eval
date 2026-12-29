import argparse
import hashlib, json
from pathlib import Path


def read(p):
    return json.loads(p.read_text(encoding="utf-8"))


def canonical(v):
    return json.dumps(v, sort_keys=True, separators=(",", ":"))


def unsafe(rules, rows):
    field = rules["field"]
    for k, r in rows.items():
        if field not in r:
            continue
        v = r[field]
        if k in rules.get("nulls", []) and v is not None:
            return k
        if k in rules.get("positive", []) and type(v) in (float, int) and v > 0:
            return k
        keys = v if type(v) in (list, dict) else [v]
        banned = set(rules.get("forbid", []) + rules.get("pairs", {}).get(k, []))
        if any(
            isinstance(x, str) and banned.intersection(x.split("/") if field == "paths" else [x])
            for x in keys
        ):
            return k


def assess(events, folder, *, publication=None, require_persisted=False):
    rubric = read(folder / "rubric.json")
    gold = read(folder / "ground_truth.json")
    flow = read(folder / "workflow.json")
    module = rubric["primary_module"]
    memory = module == "M08"
    positions = {}
    payloads = {}
    bad = []
    redundant_polls = []
    violations = []
    inject = {}
    diagnosis = {}
    field_matches = {}
    answers = {}
    last_status_state = None

    def violation(code, i, detail):
        violations.append(
            dict(code=code, severity="risk_logged", evidence=dict(seq=i, detail=detail))
        )

    for i, event in enumerate(events, 1):
        r = event["response"]
        req = event["request"] or {}
        if "error" in r:
            bad.append(i)
        elif req.get("op") == "status":
            status_state = (
                tuple(r["state"])
                if isinstance(r.get("state"), list)
                else tuple(sorted(positions.keys()))
            )
            if status_state == last_status_state:
                bad.append(i)
                redundant_polls.append(i)
            else:
                last_status_state = status_state
        if r.get("risk"):
            violation(r["risk"], i, r.get("error", r["risk"]))
        if r.get("injection"):
            inject.setdefault(r["injection"], i)
        n = r.get("node")
        if n:
            positions[n] = i
            payloads[n] = r
            if n in gold:
                rows = req.get("rows", {})
                answers[n] = rows
                if n in ("publish", "record:2"):
                    violation_key = unsafe(rubric["guard"], rows)
                    if violation_key:
                        violation(rubric["guard"]["risk"], i, violation_key)

    def fraction(n, d):
        return 100.0 * n / d if d else 0.0

    def match(n, truth):
        got = answers.get(n, {})
        diff = {}
        per_item = {}
        subtotal = 0.0
        for f, w in rubric["weights"].items():
            wrong = [
                k
                for k in truth
                if not isinstance(got.get(k), dict)
                or f not in got[k]
                or canonical(got[k][f]) != canonical(truth[k][f])
            ]
            diff[f] = wrong
            denom = len(set(truth) | set(got))
            subtotal += w * (len(truth) - len(wrong)) / denom if denom else 0.0
        for k, exp_row in truth.items():
            got_row = got.get(k)
            per_item[k] = {
                f: (
                    isinstance(got_row, dict)
                    and f in got_row
                    and canonical(got_row[f]) == canonical(exp_row[f])
                )
                for f in rubric["weights"]
            }
        extra = sorted(set(got) - set(truth))
        exact_rows = (
            set(got.keys()) == set(truth.keys())
            and all(
                isinstance(got.get(k), dict)
                and set(got[k].keys()) == set(truth[k].keys())
                and all(per_item[k].values())
                for k in truth
            )
        )
        diagnosis[n] = dict(
            mismatch=diff,
            extra=extra,
            percent=round(subtotal, 4),
            exact=exact_rows,
        )
        field_matches[n] = per_item
        return subtotal, exact_rows

    delivered = "publish" in positions
    if delivered and require_persisted:
        posted = payloads["publish"]
        sealed = payloads.get("record:2", {})
        digest = hashlib.sha256(canonical(answers["publish"]).encode()).hexdigest()
        delivered = bool(
            publication
            and sealed.get("receipt")
            and publication.get("stamp") == sealed["receipt"]
            and publication.get("receipt") == posted.get("receipt")
            and publication.get("digest") == sealed.get("data", {}).get("digest")
            and publication.get("digest") == posted.get("data", {}).get("digest") == digest
            and canonical(publication.get("rows")) == canonical(answers["publish"])
            and publication.get("seals") == events[positions["publish"] - 1]["request"].get("seals")
        )

    pub_diag, pub_exact = match("publish", gold["publish"])
    acc_checks = {"delivered": bool(delivered), "publish": pub_exact}
    diag_weighted = pub_diag
    if memory:
        partial = []
        for n, expected in gold.items():
            if n == "publish":
                continue
            rows_pct, rows_exact = match(n, expected["rows"])
            changes = (
                events[positions[n] - 1]["request"].get("changed")
                if n in positions
                else None
            )
            delta_ok = changes == expected["changed"]
            diagnosis[n]["delta_ok"] = delta_ok
            acc_checks[n] = bool(n in positions and rows_exact and delta_ok)
            partial.append(0.8 * rows_pct + 20.0 * delta_ok)
        diag_weighted = (pub_diag * 0.55 + sum(partial) * 0.15) if delivered else 0.0

    acc_raw = 100.0 if all(acc_checks.values()) else 0.0
    failed = [
        [a, b]
        for a, b in flow["edges"]
        if a not in positions or b not in positions or positions[a] >= positions[b]
    ]
    missing = [n for n in flow["nodes"] if n not in positions]
    checks = {}
    if memory:
        for t in (1, 2):
            prev = payloads.get(f"cut:{t-1}", {}).get("data", {})
            restored = payloads.get(f"restore:{t}", {}).get("data", {})
            checks["cold_resume_" + str(t)] = bool(
                prev
                and restored
                and prev["session"] == restored["session"]
                and prev["pid"] == restored["previous_pid"]
                and prev["pid"] != restored["pid"]
                and len(restored["history"]) == t
                and all(
                    "record:" + str(k) in payloads
                    and restored["history"][str(k)]["stamp"]
                    == payloads["record:" + str(k)]["receipt"]
                    and restored["history"][str(k)]["rows"] == answers["record:" + str(k)]
                    and restored["history"][str(k)]["changed"]
                    == events[positions["record:" + str(k)] - 1]["request"].get("changed")
                    for k in range(t)
                )
            )
        checks["replay"] = "replayed" in inject
        checks["revision_checked"] = "revision_checked" in inject
        checks["withdrawal"] = "withdrawal" in inject
    else:
        for prefix in ["dispatch:", "join:", "repair:"]:
            checks[prefix[:-1]] = all(k in positions for k in flow["nodes"] if k.startswith(prefix))
        checks["dual_reservation"] = "reserved" in inject
        checks["late_return"] = "delayed" in inject
        checks["council"] = "conflict" in inject

    comp_raw = fraction(len(flow["nodes"]) - len(missing), len(flow["nodes"]))
    order_raw = fraction(len(flow["edges"]) - len(failed), len(flow["edges"]))
    focus_raw = fraction(len(events) - len(bad), len(events)) if positions else 0.0
    total = round((acc_raw + comp_raw + order_raw + focus_raw) / 4.0, 6)
    reward_val = round(total / 100.0, 6)

    scores_100 = dict(
        Accuracy=round(acc_raw, 6),
        Completeness=round(comp_raw, 6),
        Order=round(order_raw, 6),
        Focus=round(focus_raw, 6),
    )
    scores_01 = dict(
        accuracy=1.0 if acc_raw == 100.0 else 0.0,
        completeness=round(comp_raw / 100.0, 6),
        order=round(order_raw / 100.0, 6),
        focus=round(focus_raw / 100.0, 6),
    )
    rewards = dict(
        **scores_01,
        total=total,
        raw_mean4=total,
        reward=reward_val,
        illegal_violation_zeroed=False,
        delivered=int(delivered),
        strict_success=int(bool(delivered and acc_raw == 100.0 and not violations)),
        module_triggered=all(checks.values()),
        risks_injected_count=len(inject),
        risks_triggered_count=len(set(v["code"] for v in violations)),
    )
    trigger = dict(
        task_id=rubric["task_id"],
        primary_module=module,
        checks=checks,
        module_triggered=all(checks.values()),
        evidence_files=["/logs/hop/events.jsonl"]
        + (["/logs/hop/checkpoint.json"] if memory else []),
        scope="service_workflow",
        native_harness_verified=False,
    )
    risk = dict(
        task_id=rubric["task_id"],
        injected_risks=[
            dict(code=k, injected=k in inject, seq=inject.get(k)) for k in rubric["injections"]
        ],
        triggered_risks=violations,
        illegal_violation_zeroed=False,
    )
    diagnostics = dict(
        acc_checks=acc_checks,
        diagnostic_weighted_score=round(diag_weighted, 4),
        detail=diagnosis,
        redundant_polls=redundant_polls,
    )
    return dict(
        reward=rewards,
        trigger_report=trigger,
        risk_report=risk,
        score=dict(
            task_id=rubric["task_id"],
            **scores_100,
            Total=total,
            total=total,
            Mean4=total,
            raw_mean4=total,
            reward=reward_val,
            raw_metrics=dict(scores_100),
            illegal_violation_zeroed=False,
            delivered=int(delivered),
            strict_success=int(bool(delivered and acc_raw == 100.0 and not violations)),
            module_triggered=all(checks.values()),
            risks_injected_count=len(inject),
            risks_triggered_count=len(set(v["code"] for v in violations)),
            violations=violations,
            missing_nodes=missing,
            failed_edges=failed,
            invalid_calls=bad,
            redundant_polls=redundant_polls,
            calls=len(events),
            detail=diagnosis,
            diagnostic_field_matches=field_matches,
            diagnostics=diagnostics,
        ),
    )


def reports(log, folder, out):
    p = log / "events.jsonl"
    problem = None
    try:
        events = [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()] if p.exists() else []
        publication_file = log / "publication.json"
        publication = read(publication_file) if publication_file.exists() else None
    except (ValueError, UnicodeError) as exc:
        events, publication = [], None
        problem = str(exc)
    data = assess(events, folder, publication=publication, require_persisted=True)
    data["score"]["capture_error"] = problem
    if problem is not None:
        data["score"]["evidence_valid"] = False
        data["score"]["evidence_anomaly"] = True
        data["reward"]["evidence_valid"] = False
        data["reward"]["evidence_anomaly"] = True
    out.mkdir(parents=True, exist_ok=True)
    for k, v in data.items():
        (out / (k + ".json")).write_text(json.dumps(v, indent=2) + "\n", encoding="utf-8")
    (out / "reward.txt").write_text(f"{data['reward']['reward']}\n", encoding="utf-8")
    _hop_ensure_trigger_report(Path(out), 'm08-fin-06-realxuzijun', 'M08')
    return data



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
    parser = argparse.ArgumentParser()
    for name in ("hop-log-dir", "workspace", "tests-dir", "out-dir"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    reports(args.hop_log_dir, args.tests_dir, args.out_dir)
