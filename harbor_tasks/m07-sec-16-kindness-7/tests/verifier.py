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
    """Rebuild the live receipt. A guessed step or a matched total cannot prove a signature."""
    zone = key.split("/", 1)[1]
    published = actual.get("publish")
    if "receipts" not in issued or not isinstance(published, dict):
        return False
    run = issued["r1"]["run"]
    candidates = [r for r in issued["receipts"][zone]
                  if r["run"] == run and r["desk"] == zone]
    require(bool(candidates))
    newest = sorted(candidates, key=lambda r: r["step"])[-1]
    lines = dict(newest["lines"])
    version = newest["step"]
    patch = actual.get("patch/" + zone)
    if isinstance(patch, dict):
        lines.update(patch)
        version += 1
    intended = {k: v for k, v in published.items() if k.startswith(zone + "/")}
    return (bool(intended) and dump(lines) == dump(intended)
            and dump(actual[key]) == dump({"run":run, "step":version}))


def score(snap):
    final, commits = replay(snap)
    truth, wf = load("ground_truth"), load("workflow")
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
    for key in set(action) - set(wf["nodes"]):
        del action[key]
        conditional[key] = {"required": False, "submitted": key in actual}
    # Trusted return to the agent is a prerequisite for an attestation.
    views=[(row["tx"],row["actor"],json.loads(row["packet"])["notices"]) for row in snap["journal"] if row["kind"]=="view"]
    issued = {r["id"]: json.loads(r["body"]) for r in snap["notices"]}
    unconfirmed=[]
    inconsistent=[]
    for key,topic in truth["verify_after"].items():
        after=final.get("patch/"+key.split("/")[-1],(0,None))[0]
        if key in final and not any(after<tx<final[key][0] and topic in topics and actor==snap["journal"][final[key][0]-1]["actor"] for tx,actor,topics in views):
            unconfirmed.append(key)
            action[key]=False
        elif key in final and not witnessed(key, actual, issued):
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
        applicable_edges=edges,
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
                    for e in r["applicable_edges"]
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
    _hop_ensure_trigger_report(Path(out), 'm07-sec-16-kindness-7', 'M07')
    # Harbor reads this scalar before the bind-mounted logs are chowned.
    (out / "reward.txt").chmod(0o644)
    print(r["counts"], r["reward"])
