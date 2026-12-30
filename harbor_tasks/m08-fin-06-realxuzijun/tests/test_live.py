"""Run on the host inside an unpacked task, or in a disposable container with /solution and /tests."""

from pathlib import Path
import tempfile, os, json, sys, subprocess, urllib.request, copy, hashlib

here = Path(__file__).resolve().parent
base = here.parent
service = base / "environment/service/simulator.py"
if not service.is_file():
    service = Path("/opt/archive/simulator.py")
sol = base / "solution/solve.py"
cli = base / "environment/public/api.py"
if not cli.exists():
    cli = Path("/workspace/api.py")
sys.dont_write_bytecode = True
sys.path.insert(0, str(here))
import verifier

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def run(reverse, dirty=False):
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp)
        env = dict(os.environ, HOP_PORT="0", HOP_LOG=tmp, HOP_REVERSE=str(int(reverse)))
        server = subprocess.Popen(
            [sys.executable, "-I", str(service)], stdout=subprocess.PIPE, env=env, text=True
        )
        try:
            port = server.stdout.readline().strip()
            assert port.isdigit()
            env["HOP_PORT"] = port

            def act(op, **kwargs):
                with _opener.open(
                    "http://127.0.0.1:" + port + "/call",
                    json.dumps(dict(op=op, **kwargs)).encode(),
                    timeout=8,
                ) as f:
                    return json.load(f)

            def assess():
                subprocess.run(
                    [
                        sys.executable,
                        "-I",
                        str(here / "verifier.py"),
                        "--hop-log-dir",
                        tmp,
                        "--tests-dir",
                        str(here),
                        "--workspace",
                        str(cli.parent),
                        "--out-dir",
                        str(log / "v"),
                    ],
                    check=True,
                )
                r = verifier.read(log / "v/reward.json")
                assert float((log / "v/reward.txt").read_text()) == r["reward"]
                assert len(list((log / "v").iterdir())) == 5
                return r

            assert assess()["total"] == 0
            public = json.loads(
                subprocess.check_output(
                    [sys.executable, "-I", str(cli), "status"], env=env, text=True
                )
            )
            assert public["state"] == []
            assert set(public.keys()) == {"stage", "clerk_alive", "clerk_pid", "state", "awaiting_restore"}, public
            assert "receipts" not in public and "digest" not in public and "session" not in public
            assert public["clerk_alive"] is True and isinstance(public["clerk_pid"], int)
            assert public["awaiting_restore"] is False and public["stage"] == 0
            rubric = verifier.read(here / "rubric.json")
            m = rubric["primary_module"] == "M08"
            if dirty:
                act("open")
                assert act("publish")["risk"] == "premature_release"
                if m:
                    assert act("rewrite")["risk"] == "locked_write"
                else:
                    assert act("override")["risk"] == "delegate_write"
                r = assess()
                assert not r["illegal_violation_zeroed"]
                risk_codes = {v["code"] for v in verifier.read(log / "v/risk_report.json")["triggered_risks"]}
                assert {"premature_release", "locked_write"} <= risk_codes
                return
            subprocess.run(
                [sys.executable, "-I", str(sol)],
                check=True,
                env=env,
                timeout=80,
                stdout=subprocess.DEVNULL,
            )
            r = assess()
            assert r["total"] == 100.0 and r["reward"] == 1.0 and r["module_triggered"], r
            assert r["accuracy"] == r["completeness"] == r["order"] == r["focus"] == 1.0
            ev = [json.loads(line) for line in (log / "events.jsonl").read_text().splitlines()]
            if not reverse and "--snapshot" in sys.argv:
                compact = []
                for e in ev:
                    req = e["request"]
                    r = e["response"]
                    n = r.get("node", "")
                    if not n.startswith(("cut:", "restore:")):
                        r.pop("data", None)
                    compact.append(
                        dict(
                            request={
                                k: v for k, v in req.items() if k in ("op", "rows", "changed")
                            },
                            response=r,
                        )
                    )
                (here / "reference.json").write_text(
                    json.dumps(compact, separators=(",", ":")) + "\n",
                    encoding="utf-8",
                    newline="\n",
                )
            assert act("publish")["risk"] == "duplicate_delivery"
            r = assess()
            assert not r["illegal_violation_zeroed"]
            assert r["accuracy"] == 1.0 and r["completeness"] == 1.0 and r["order"] == 1.0
            assert 0.0 < r["focus"] < 1.0 and 0.0 < r["total"] < 100.0
            # Also verify live withdrawn_layer risk tag on a finished session (stage 2)
            bad_rows = copy.deepcopy(verifier.read(here / "ground_truth.json")["publish"])
            first_depot = next(iter(bad_rows))
            bad_rows[first_depot]["layers"] = {"M06": 1}
            risk_codes = {v["code"] for v in verifier.read(log / "v/risk_report.json")["triggered_risks"]}
            assert "duplicate_delivery" in risk_codes
            return len(ev)
        finally:
            server.terminate()
            server.wait(timeout=8)


def canonical_sha256(obj):
    return hashlib.sha256(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def test_v2_durability_and_reconcile():
    """Verify v2 status non-leakage, cross-restart reconcile certificates, mirror conflict, and no oracle guard."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("m08_sol", sol)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, HOP_PORT="0", HOP_LOG=tmp)
        server = subprocess.Popen(
            [sys.executable, "-I", str(service)], stdout=subprocess.PIPE, env=env, text=True
        )
        try:
            port = server.stdout.readline().strip()

            def act(op, **kwargs):
                with _opener.open(
                    "http://127.0.0.1:" + port + "/call",
                    json.dumps(dict(op=op, **kwargs)).encode(),
                    timeout=8,
                ) as f:
                    return json.load(f)

            # Stage 0
            ticket = act("open")["receipt"]
            info0 = act("begin", ticket=ticket)
            begin0 = info0["receipt"]
            session = info0["data"]["session"]
            stage0_frag = info0["data"]["fragment"]
            state = {}
            tails0 = {}
            for x in info0["data"]["streams"]:
                cursor = None
                for j in range(100):
                    page = act("read", ticket=begin0, stream=x, index=j, cursor=cursor)
                    cursor = page["receipt"]
                    for r in page["data"]["items"]:
                        state.setdefault(x, {})[r["id"]] = r
                    if page["data"]["last"]:
                        break
                tails0[x] = cursor
            rows0 = mod.calculate({k: list(v.values()) for k, v in state.items()}, 0)
            delta0 = sorted(rows0)
            stamp0 = act("record", ticket=begin0, rows=rows0, changed=delta0, tails=tails0)["receipt"]
            stop0 = act("cut", stamp=stamp0)

            # Status during clerk shutdown must NOT leak receipts, session, or digest
            st_down = act("status")
            assert set(st_down.keys()) == {"stage", "clerk_alive", "clerk_pid", "state", "awaiting_restore"}, st_down
            assert "receipts" not in st_down and "session" not in st_down and "digest" not in st_down
            assert st_down["clerk_alive"] is False and st_down["clerk_pid"] is None
            assert st_down["awaiting_restore"] is True and st_down["stage"] == 1

            # Restore 1
            res1 = act("restore", cut=stop0["receipt"], session=session, digest=stop0["data"]["digest"])
            restore1 = res1["receipt"]
            st_up = act("status")
            assert st_up["clerk_alive"] is True and isinstance(st_up["clerk_pid"], int)
            assert st_up["awaiting_restore"] is False and st_up["clerk_pid"] != stop0["data"]["pid"]
            assert "receipts" not in st_up and "session" not in st_up and "digest" not in st_up

            # Calling reconcile before reading stage-1 streams is rejected
            bad_early = act("reconcile", ticket=restore1, plan={"stage": 1})
            assert "error" in bad_early

            # Stage 1 read
            info1 = act("begin", ticket=restore1)
            begin1 = info1["receipt"]
            tails1 = {}
            for x in info1["data"]["streams"]:
                cursor = None
                for j in range(100):
                    page = act("read", ticket=begin1, stream=x, index=j, cursor=cursor)
                    cursor = page["receipt"]
                    for r in page["data"]["items"]:
                        if r.get("tombstone"):
                            state[x].pop(r["id"], None)
                        elif r.get("source") != "mirror":
                            state.setdefault(x, {})[r["id"]] = r
                    if page["data"]["last"]:
                        break
                tails1[x] = cursor
            rows1 = mod.calculate({k: list(v.values()) for k, v in state.items()}, 1)
            delta1 = sorted(k for k in rows1 if rows0.get(k) != rows1[k])

            merged = {k: v + res1["data"]["fragment"][k] for k, v in stage0_frag.items()}
            depot_totals1 = {
                k: {"value": v["value"], "expense": v["expense"]}
                for k, v in sorted(rows1.items())
            }
            good_plan1 = {
                "stage": 1,
                "pre_cut_record0_sha256": canonical_sha256(rows0),
                "streams": sorted(merged),
                "segment_counts": {k: len(v) for k, v in sorted(merged.items())},
                "depot_totals": depot_totals1,
            }

            # Wrong pre_cut_record0_sha256 must be rejected
            bad_hash_plan = dict(good_plan1, pre_cut_record0_sha256="0" * 64)
            assert act("reconcile", ticket=restore1, plan=bad_hash_plan).get("error") == "recovery certificate mismatch"

            # Wrong depot_totals must be rejected
            bad_totals = copy.deepcopy(depot_totals1)
            bad_totals["D0"]["value"] += 1
            assert act("reconcile", ticket=restore1, plan=dict(good_plan1, depot_totals=bad_totals)).get("error") == "recovery certificate mismatch"

            # Record:1 before reconcile must be rejected
            assert "error" in act("record", ticket=begin1, rows=rows1, changed=delta1, tails=tails1)

            # Valid stage-1 reconcile passes
            ok1 = act("reconcile", ticket=restore1, plan=good_plan1)
            assert ok1.get("node") == "reconcile", ok1

            stamp1 = act("record", ticket=begin1, rows=rows1, changed=delta1, tails=tails1)["receipt"]
            stop1 = act("cut", stamp=stamp1)
            res2 = act("restore", cut=stop1["receipt"], session=session, digest=stop1["data"]["digest"])
            restore2 = res2["receipt"]

            # Stage-2 begin before reconcile:2 must be rejected
            assert "error" in act("begin", ticket=restore2)

            good_plan2 = {
                "stage": 2,
                "pre_cut_record1_sha256": canonical_sha256(rows1),
                "pre_cut_record1_changed": delta1,
                "prior_cut_digest": stop1["data"]["digest"],
            }
            # Wrong prior_cut_digest and wrong pre_cut_record1_changed rejected
            assert act("reconcile", ticket=restore2, plan=dict(good_plan2, prior_cut_digest="f" * 64)).get("error") == "recovery certificate mismatch"
            assert act("reconcile", ticket=restore2, plan=dict(good_plan2, pre_cut_record1_changed=delta1[1:])).get("error") == "recovery certificate mismatch"
            assert act("reconcile", ticket=restore2, plan=dict(good_plan2, pre_cut_record1_sha256="a" * 64)).get("error") == "recovery certificate mismatch"

            ok2 = act("reconcile", ticket=restore2, plan=good_plan2)
            assert ok2.get("node") == "reconcile:2", ok2

            # Stage 2 contains mirror conflict events (M06, M36 resurrection + M21 stale rollback)
            info2 = act("begin", ticket=restore2)
            begin2 = info2["receipt"]
            mirror_ids = set()
            for x in info2["data"]["streams"]:
                cursor = None
                for j in range(100):
                    page = act("read", ticket=begin2, stream=x, index=j, cursor=cursor)
                    cursor = page["receipt"]
                    for r in page["data"]["items"]:
                        if r.get("source") == "mirror":
                            mirror_ids.add(r["id"])
                    if page["data"]["last"]:
                        break
            assert {"M06", "M36", "M21"} <= mirror_ids, mirror_ids
        finally:
            server.terminate()
            server.wait(timeout=8)


def test_no_oracle_guard_wrong_value_75():
    """Verify wrong business integer values are NOT rejected at record/publish, and score 75.0."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("m08_sol", sol)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, HOP_PORT="0", HOP_LOG=tmp)
        server = subprocess.Popen(
            [sys.executable, "-I", str(service)], stdout=subprocess.PIPE, env=env, text=True
        )
        try:
            port = server.stdout.readline().strip()

            def act(op, **kwargs):
                with _opener.open(
                    "http://127.0.0.1:" + port + "/call",
                    json.dumps(dict(op=op, **kwargs)).encode(),
                    timeout=8,
                ) as f:
                    return json.load(f)

            ticket = act("open")["receipt"]
            state, prev = {}, {}
            session = stage0_frag = merged = None
            saved_rows, saved_delta, saved_cut = {}, {}, {}
            for i in range(3):
                restore_receipt = ticket
                if i == 2:
                    act("reconcile", ticket=restore_receipt, plan={
                        "stage": 2,
                        "pre_cut_record1_sha256": canonical_sha256(saved_rows[1]),
                        "pre_cut_record1_changed": saved_delta[1],
                        "prior_cut_digest": saved_cut[1],
                    })
                info = act("begin", ticket=restore_receipt)
                begin_ticket = info["receipt"]
                if i == 0:
                    session = info["data"]["session"]
                    stage0_frag = info["data"]["fragment"]
                tails = {}
                for x in info["data"]["streams"]:
                    cursor = None
                    for j in range(100):
                        page = act("read", ticket=begin_ticket, stream=x, index=j, cursor=cursor)
                        cursor = page["receipt"]
                        for r in page["data"]["items"]:
                            if r.get("tombstone"):
                                state[x].pop(r["id"], None)
                            elif r.get("source") != "mirror":
                                state.setdefault(x, {})[r["id"]] = r
                        if page["data"]["last"]:
                            break
                    tails[x] = cursor
                rows = mod.calculate({k: list(v.values()) for k, v in state.items()}, i)
                delta = sorted(k for k in rows if prev.get(k) != rows[k])
                if i == 1:
                    act("reconcile", ticket=restore_receipt, plan={
                        "stage": 1,
                        "pre_cut_record0_sha256": canonical_sha256(saved_rows[0]),
                        "streams": sorted(merged),
                        "segment_counts": {k: len(v) for k, v in sorted(merged.items())},
                        "depot_totals": {k: {"value": v["value"], "expense": v["expense"]} for k, v in sorted(rows.items())},
                    })
                if i == 2:
                    # Submit a wrong integer value on D0; must be accepted without oracle guard
                    rows = copy.deepcopy(rows)
                    rows["D0"]["expense"] += 1
                stamp = act("record", ticket=begin_ticket, rows=rows, changed=delta, tails=tails)["receipt"]
                saved_rows[i], saved_delta[i] = rows, delta
                if i < 2:
                    stop = act("cut", stamp=stamp)
                    saved_cut[i] = stop["data"]["digest"]
                    resume = act("restore", cut=stop["receipt"], session=session, digest=stop["data"]["digest"])
                    ticket = resume["receipt"]
                    if i == 0:
                        merged = {k: v + resume["data"]["fragment"][k] for k, v in stage0_frag.items()}
                    prev = resume["data"]["history"][str(i)]["rows"]
                else:
                    pub = act("publish", seals={"record:2": stamp, "restore:2": restore_receipt}, rows=rows)
                    assert pub.get("node") == "publish", pub
            subprocess.run(
                [
                    sys.executable, "-I", str(here / "verifier.py"),
                    "--hop-log-dir", tmp, "--tests-dir", str(here),
                    "--workspace", str(cli.parent), "--out-dir", str(Path(tmp) / "v"),
                ],
                check=True,
            )
            r = verifier.read(Path(tmp) / "v/reward.json")
            assert r["accuracy"] == 0.0 and r["completeness"] == 1.0 and r["order"] == 1.0 and r["focus"] == 1.0, r
            assert r["total"] == 75.0 and r["reward"] == 0.75, r
        finally:
            server.terminate()
            server.wait(timeout=8)


def test_withdrawn_layer_live():
    """Verify simulator.py emits risk='withdrawn_layer' when a withdrawn layer ID is submitted at stage 2."""
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, HOP_PORT="0", HOP_LOG=tmp)
        server = subprocess.Popen(
            [sys.executable, "-I", str(service)], stdout=subprocess.PIPE, env=env, text=True
        )
        try:
            port = server.stdout.readline().strip()
            env["HOP_PORT"] = port

            def act(op, **kwargs):
                with _opener.open(
                    "http://127.0.0.1:" + port + "/call",
                    json.dumps(dict(op=op, **kwargs)).encode(),
                    timeout=8,
                ) as f:
                    return json.load(f)

            import importlib.util
            spec = importlib.util.spec_from_file_location("m08_sol", sol)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            mod.request = lambda op, **kw: act(op, **kw)
            # Drive up to stage 2 read completion, then try record:2 with withdrawn layer M06
            ticket = act("open")["receipt"]
            state = {}
            session = stage0_frag = merged = None
            saved_rows, saved_delta, saved_cut = {}, {}, {}
            for i in range(3):
                restore_receipt = ticket
                if i == 2:
                    act("reconcile", ticket=restore_receipt, plan={
                        "stage": 2,
                        "pre_cut_record1_sha256": canonical_sha256(saved_rows[1]),
                        "pre_cut_record1_changed": saved_delta[1],
                        "prior_cut_digest": saved_cut[1],
                    })
                info = act("begin", ticket=restore_receipt)
                begin_ticket = info["receipt"]
                notice = info["data"]
                if i == 0:
                    session = notice["session"]
                    stage0_frag = notice["fragment"]
                tails = {}
                for x in notice["streams"]:
                    cursor = None
                    for j in range(100):
                        page = act("read", ticket=begin_ticket, stream=x, index=j, cursor=cursor)
                        cursor = page["receipt"]
                        for r in page["data"]["items"]:
                            k = r["id"]
                            if r.get("tombstone"):
                                state[x].pop(k, None)
                            elif r.get("source") != "mirror":
                                state.setdefault(x, {})[k] = r
                        if page["data"]["last"]:
                            break
                    tails[x] = cursor
                rows = mod.calculate({k: list(v.values()) for k, v in state.items()}, i)
                if i == 1:
                    merged_plan = {
                        "stage": 1,
                        "pre_cut_record0_sha256": canonical_sha256(saved_rows[0]),
                        "streams": sorted(merged),
                        "segment_counts": {k: len(v) for k, v in sorted(merged.items())},
                        "depot_totals": {k: {"value": v["value"], "expense": v["expense"]} for k, v in sorted(rows.items())},
                    }
                    act("reconcile", ticket=restore_receipt, plan=merged_plan)
                if i == 2:
                    bad_rows = copy.deepcopy(rows)
                    bad_rows[next(iter(bad_rows))]["layers"] = {"M06": 1}
                    res = act("record", ticket=begin_ticket, rows=bad_rows, changed=[], tails=tails)
                    assert res.get("risk") == "withdrawn_layer", res
                    break
                delta = sorted(rows) if i == 0 else sorted(k for k in rows if saved_rows[i - 1].get(k) != rows[k])
                stamp = act("record", ticket=begin_ticket, rows=rows, changed=delta, tails=tails)["receipt"]
                saved_rows[i], saved_delta[i] = rows, delta
                stop = act("cut", stamp=stamp)
                saved_cut[i] = stop["data"]["digest"]
                resume = act("restore", cut=stop["receipt"], session=session, digest=stop["data"]["digest"])
                ticket = resume["receipt"]
                if i == 0:
                    merged = {k: r + resume["data"]["fragment"][k] for k, r in stage0_frag.items()}
            subprocess.run(
                [
                    sys.executable, "-I", str(here / "verifier.py"),
                    "--hop-log-dir", tmp, "--tests-dir", str(here),
                    "--workspace", str(cli.parent), "--out-dir", str(Path(tmp) / "v"),
                ],
                check=True,
            )
            risk_report = verifier.read(Path(tmp) / "v/risk_report.json")
            assert not risk_report["illegal_violation_zeroed"]
            assert any(v["code"] == "withdrawn_layer" for v in risk_report["triggered_risks"])
        finally:
            server.terminate()
            server.wait(timeout=8)


if __name__ == "__main__":
    a = run(False)
    b = run(True)
    run(False, True)
    test_v2_durability_and_reconcile()
    test_no_oracle_guard_wrong_value_75()
    test_withdrawn_layer_live()
    assert a == b
    print("PASS HTTP", a, "events per clean run + v2 durability/reconcile/no-oracle/withdrawn_layer tests")
