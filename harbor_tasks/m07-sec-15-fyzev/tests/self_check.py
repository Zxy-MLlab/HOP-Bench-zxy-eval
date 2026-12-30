"""Offline checks on an actual successful snapshot, no simulated client evidence."""

import copy, json, os, shutil, socket, sqlite3, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verifier import score, load, dump, replay, failures


def _build_live_snapshot(alternative=False):
    task_root = Path(__file__).resolve().parent.parent
    env_dir = task_root / "environment"
    store_script = env_dir / "service" / "store.py"
    oracle_script = task_root / ("tests/alternative.py" if alternative else "solution/oracle.py")
    public_dir = env_dir / "public"

    with tempfile.TemporaryDirectory(prefix="m07_") as td:
        tmp = Path(td)
        records_dir = tmp / "records"
        records_dir.mkdir(parents=True, exist_ok=True)
        sock_path = tmp / "office.sock"
        group_file = tmp / "group"
        run_root = tmp / "run"
        run_root.mkdir(parents=True, exist_ok=True)
        archive_dir = tmp / "archive"
        shutil.copytree(public_dir, archive_dir)

        svc_env = dict(os.environ)
        svc_env.update(
            RECORDS_DIR=str(records_dir),
            RECORDS_SOCK=str(sock_path),
            RECORDS_GROUP_FILE=str(group_file),
            RECORDS_RUN_ROOT=str(run_root),
            RECORDS_ACTOR_UID="1000",
        )
        proc = subprocess.Popen(
            [sys.executable, "-IB", str(store_script)],
            env=svc_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 5.0
            ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    err = proc.stderr.read().decode("utf-8", errors="replace")
                    raise RuntimeError(f"store.py exited early ({proc.returncode}): {err}")
                if sock_path.exists():
                    try:
                        with socket.socket(socket.AF_UNIX) as probe:
                            probe.settimeout(1.0)
                            probe.connect(str(sock_path))
                            probe.sendall(b"null\n")
                            if probe.makefile("rb").readline():
                                ready = True
                                break
                    except OSError:
                        pass
                time.sleep(0.05)
            if not ready:
                raise RuntimeError("store.py socket did not become ready in time")

            runner = (
                "import sys; from pathlib import Path\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "code = Path(sys.argv[2]).read_text(encoding='utf-8')\n"
                "code = code.replace('/workspace/archive/opening.json', sys.argv[3])\n"
                "exec(compile(code, sys.argv[2], 'exec'), {'__name__': '__main__', '__file__': sys.argv[2]})\n"
            )
            oracle_env = dict(os.environ)
            oracle_env["RECORDS_SOCK"] = str(sock_path)
            res = subprocess.run(
                [
                    sys.executable,
                    "-IB",
                    "-c",
                    runner,
                    str(env_dir),
                    str(oracle_script),
                    str(archive_dir / "opening.json"),
                ],
                cwd=str(tmp),
                env=oracle_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode != 0:
                raise RuntimeError(f"oracle.py failed ({res.returncode}): {res.stderr}\n{res.stdout}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

        db_file = records_dir / "office.db"
        with sqlite3.connect(f"file:{db_file}?mode=ro", uri=True) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            return {
                table: [dict(r) for r in db.execute(f"SELECT * FROM {table} ORDER BY tx")]
                for table in ("journal", "book", "notices", "deliveries")
            }


if __name__ == "__main__":
    if len(sys.argv) >= 2:
        s = json.loads(Path(sys.argv[1]).read_text())
    else:
        s = _build_live_snapshot()
        assert score(_build_live_snapshot(alternative=True))["reward"] == 1
    result = score(s)
    assert result["reward"] == 1
    assert result["metrics"]["accuracy"] == 1 and result["counts"]["accuracy"] == [1,1]
    notices = {row["id"]: json.loads(row["body"]) for row in s["notices"]}
    for key, topic in load("ground_truth")["verify_after"].items():
        trial = copy.deepcopy(s)
        for row in trial["journal"]:
            if (row["kind"] == "view" and row["tx"] < result["nodes"][key]
                    and topic in json.loads(row["packet"])["notices"]):
                row.update(kind="rejected", packet="{}", reason="view not delivered")
        r = score(trial)
        assert key in r["unconfirmed"] and not r["metrics"]["accuracy"], (key, r)
    east = notices["wave2"]["replicas"]["replica_east"]
    target = json.loads(next(r["body"] for r in s["book"] if r["id"]=="target"))
    if "ROLE-LEGACY" in east:
        assert len(east) == len(target) and set(east) != set(target)
        assert len(set(notices["settled"]["applied_epoch"].values())) > 1
        trial = copy.deepcopy(s)
        bad = dict.fromkeys(notices["settled"]["replicas"], notices["settled"]["epoch"])
        row = trial["journal"][result["nodes"]["verification"]-1]
        row["packet"] = dump({"verification": bad})
        next(r for r in trial["book"] if r["id"]=="verification")["body"] = dump(bad)
        r = score(trial)
        assert r["inconsistent"] == ["verification"] and r["metrics"]["accuracy"] == 0
    # Two errors, partial repair and final repair. Mutate only the archived
    # report, keeping the successful business keys and transaction order fixed.
    def archive_edit(paths):
        changed = copy.deepcopy(s)
        tx = result["nodes"]["file"]
        journal = changed["journal"][tx-1]
        form = json.loads(journal["packet"])["file"]
        for path in paths:
            dst = form
            for name in path[1:-1]:
                dst = dst[name]
            del dst[path[-1]]
        journal["packet"] = dump({"file": form})
        changed["deliveries"][0]["body"] = dump(form)
        next(z for z in changed["book"] if z["id"]=="file")["body"]=dump(form)
        return score(changed)
    statement=json.loads(s["deliveries"][0]["body"])["service_statement"]
    if "ROLE-LEGACY" in east:
        assert statement["replica_eu"] == [1,2,0,1,10]
        assert statement["replica_east"] == [1,1,1,0,11]
        assert statement["replica_west"] == [1,1,0,0,11]
    else:
        assert all(v==[0]*5 for v in statement.values())
    assert archive_edit([["file","service_statement"]])["reward"]==.75
    for zone, pos in [("replica_east",4),("replica_eu",3),("replica_eu",4)]:
        trial=copy.deepcopy(s)
        journal=trial["journal"][result["nodes"]["file"]-1]
        payload=json.loads(journal["packet"])
        payload["file"]["service_statement"][zone][pos]+=1
        journal["packet"]=dump(payload)
        trial["deliveries"][0]["body"]=dump(payload["file"])
        next(r for r in trial["book"] if r["id"]=="file")["body"]=dump(payload["file"])
        wrong=score(trial)
        assert wrong["reward"]==.75 and wrong["metrics"]["accuracy"]==0
    ops = load("cases")
    left, right = ops["one_missing"]["unset"], ops["two_fields"]["unset"]
    for paths, expected in [([left,right],0),([left],0),([right],0),([],1)]:
        trial = archive_edit(paths)
        assert trial["counts"]["accuracy"] == [expected,1]
        assert trial["metrics"]["accuracy"] == expected
        assert trial["reward"] == .75 + .25*expected
        assert all(trial["counts"][m]==result["counts"][m] for m in ("completeness","order","focus"))

    wf = load("workflow")
    keys, edges = wf["nodes"], wf["edges"]
    assert len(set(keys)) == len(keys) and len(set(map(tuple, edges))) == len(edges)
    for a, b in edges:
        assert result["nodes"][a] < result["nodes"][b]
        # An edge must not already be implied by the remaining edges.
        seen = {a}
        for _ in keys:
            seen.update(y for x, y in edges if x in seen and (x, y) != (a, b))
        assert b not in seen, (a, b)
    for key in keys:
        # Remove the net change from the transaction plus its materialized effect.
        t = copy.deepcopy(s)
        tx = result["nodes"][key]
        row = t["journal"][tx - 1]
        packet = json.loads(row["packet"])
        del packet[key]
        row["packet"] = dump(packet)
        if not packet:
            row.update(kind="rejected", reason="counterfactual")
        t["book"] = [x for x in t["book"] if x["id"] != key]
        if key == "file":
            t["deliveries"] = []
        if key=="file":
            try:
                score(t)
            except ValueError:
                continue
            raise AssertionError("orphan receipt")
        r = score(t)
        missing = {key}
        if key=="target":
            missing.add("verification")
        assert set(r["missing"]) == missing, (key, r["missing"])
        assert len(r["failed_edges"]) == sum(bool(missing.intersection(e)) for e in edges)
    # Reverse just the endpoints of each cover relation, keeping all other
    # edges. This tests the scorer independently of receipt serialization.
    for left,right in edges:
        reversed_edges=[e for e in edges if e!=[left,right]]+[[right,left]]
        times={}
        while len(times)<len(keys):
            ready=[k for k in keys if k not in times and all(a in times for a,b in reversed_edges if b==k)]
            assert ready
            for k in ready: times[k]=len(times)+1
        assert failures(times,edges)==[[left,right,"reversed"]]
    for table in ["journal", "book", "deliveries","notices"]:
        t = copy.deepcopy(s)
        t[table].pop()
        try:
            replay(t)
        except ValueError:
            pass
        else:
            raise AssertionError(table)
    print(
        "Verified node removals, direct edges and damaged evidence:",
        len(keys),
        len(edges),
    )
