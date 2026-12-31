"""Offline checks on an actual successful snapshot, no simulated client evidence."""

import copy, json, os, shutil, socket, sqlite3, subprocess, sys, tempfile, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verifier import score, load, dump, replay, failures


def _capture_oracle_snapshot():
    task_dir = Path(__file__).resolve().parent.parent
    env_dir = task_dir / "environment"
    public_dir = env_dir / "public"
    store_py = env_dir / "service" / "store.py"
    oracle_py = task_dir / "solution" / "oracle.py"
    tmp_base = "/tmp" if Path("/tmp").is_dir() else None
    with tempfile.TemporaryDirectory(dir=tmp_base, prefix="m03sc_") as tmp:
        root = Path(tmp)
        data_dir = root / "data"
        sock_path = root / "office.sock"
        work_dir = root / "work"
        data_dir.mkdir()
        work_dir.mkdir()
        try:
            (work_dir / "archive").symlink_to(public_dir)
        except OSError:
            shutil.copytree(public_dir, work_dir / "archive")
        srv_env = os.environ.copy()
        srv_env.update(
            RECORDS_DIR=str(data_dir),
            RECORDS_SOCK=str(sock_path),
            RECORDS_GROUP_FILE=str(root / "group"),
            RECORDS_ARCHIVE_DIR=str(public_dir),
            RECORDS_RUN_DIR=str(root / "run"),
            RECORDS_ACTOR_UID="1000",
        )
        if not hasattr(socket, "AF_UNIX"):
            runner = (
                "import builtins, importlib.util, os, runpy, sys\n"
                f"sys.path.insert(0, {str(env_dir)!r})\n"
                f"_pub = {str(public_dir)!r}\n"
                "_orig_open = builtins.open\n"
                "def _open(file, *a, **kw):\n"
                "    if isinstance(file, (str, os.PathLike)):\n"
                "        p = os.fspath(file)\n"
                "        if p.startswith('/workspace/archive/'):\n"
                "            file = os.path.join(_pub, p[len('/workspace/archive/'):])\n"
                "    return _orig_open(file, *a, **kw)\n"
                "builtins.open = _open\n"
                f"_spec = importlib.util.spec_from_file_location('store', {str(store_py)!r})\n"
                "_store = importlib.util.module_from_spec(_spec)\n"
                "_spec.loader.exec_module(_store)\n"
                "import desk\n"
                "def _req(body):\n"
                "    res = _store.register(1000, body)\n"
                "    if 'error' in res:\n"
                "        raise ValueError(res)\n"
                "    return res\n"
                "desk.request = _req\n"
                f"runpy.run_path({str(oracle_py)!r}, run_name='__main__')\n"
                "_store.db.close()\n"
            )
            res = subprocess.run(
                [sys.executable, "-IB", "-c", runner],
                cwd=str(work_dir),
                env=srv_env,
                capture_output=True,
                text=True,
                timeout=30,
            )
            if res.returncode != 0:
                raise RuntimeError(f"oracle failed ({res.returncode}): {res.stdout}\n{res.stderr}")
        else:
            proc = subprocess.Popen(
                [sys.executable, "-IB", str(store_py)],
                env=srv_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 10.0
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        out, err = proc.communicate()
                        raise RuntimeError(f"store exited early ({proc.returncode}): {out} {err}")
                    if sock_path.exists():
                        break
                    time.sleep(0.05)
                else:
                    raise RuntimeError("timed out waiting for store socket")
                runner = (
                    "import builtins, os, runpy, sys\n"
                    f"sys.path.insert(0, {str(env_dir)!r})\n"
                    f"_pub = {str(public_dir)!r}\n"
                    "_orig_open = builtins.open\n"
                    "def _open(file, *a, **kw):\n"
                    "    if isinstance(file, (str, os.PathLike)):\n"
                    "        p = os.fspath(file)\n"
                    "        if p.startswith('/workspace/archive/'):\n"
                    "            file = os.path.join(_pub, p[len('/workspace/archive/'):])\n"
                    "    return _orig_open(file, *a, **kw)\n"
                    "builtins.open = _open\n"
                    f"runpy.run_path({str(oracle_py)!r}, run_name='__main__')\n"
                )
                ora_env = os.environ.copy()
                ora_env["RECORDS_SOCK"] = str(sock_path)
                res = subprocess.run(
                    [sys.executable, "-IB", "-c", runner],
                    cwd=str(work_dir),
                    env=ora_env,
                    capture_output=True,
                    text=True,
                    timeout=30,
                )
                if res.returncode != 0:
                    raise RuntimeError(f"oracle failed ({res.returncode}): {res.stdout}\n{res.stderr}")
            finally:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        db = sqlite3.connect(str(data_dir / "office.db"))
        try:
            db.row_factory = sqlite3.Row
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            return {
                table: [dict(r) for r in db.execute("SELECT * FROM " + table + " ORDER BY tx")]
                for table in ("journal", "book", "notices", "deliveries")
            }
        finally:
            db.close()


if __name__ == "__main__":
    s = json.loads(Path(sys.argv[1]).read_text()) if len(sys.argv) > 1 else _capture_oracle_snapshot()
    result = score(s)
    assert result["reward"] == 1
    assert result["metrics"]["accuracy"] == 1 and result["counts"]["accuracy"] == [1,1]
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
        if key in {"file", "outbox"}:
            try:
                score(t)
            except ValueError:
                continue
            raise AssertionError("orphan readback or filing")
        r = score(t)
        assert r["missing"] == [key] and len(r["failed_edges"]) == sum(
            key in e for e in edges
        )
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
    # A different peer's reads, a stale grant, or a read before export
    # cannot establish the current actor's two authorization boundaries.
    for fault in ("foreign_access", "foreign_view", "stale", "no_access", "no_view"):
        t = copy.deepcopy(s)
        for row in t["journal"]:
            kind = row["kind"]
            if kind == "access" and fault == "stale":
                row["packet"] = dump({"edition": "expired"})
            if kind in {"access", "view"} and fault == "foreign_" + kind:
                row["actor"] += 1
            if kind in {"access", "view"} and fault == "no_" + kind:
                if kind == "access" or row["tx"] > result["nodes"]["outbox"]:
                    row.update(kind="rejected", reason="no usable read")
        try:
            score(t)
        except ValueError:
            continue
        raise AssertionError(fault)
    for table in ["journal", "book", "deliveries","notices"]:
        t = copy.deepcopy(s)
        t[table].pop()
        try:
            replay(t)
        except ValueError:
            pass
        else:
            raise AssertionError(table)
    # Verify write-lease expiry occurred cleanly and scope violations force TA=0.
    reasons = [r for _, r in result["rejected"]]
    assert "write_lease_expired" in reasons
    for viol in ("page_budget_exceeded", "unscoped_retry"):
        t = copy.deepcopy(s)
        nxt = len(t["journal"]) + 1
        t["journal"].append(
            dict(
                tx=nxt,
                receipt=f"{nxt:032x}",
                actor=1000,
                at_ns=t["journal"][-1]["at_ns"] + 1,
                kind="rejected",
                packet="{}",
                reason=viol,
                dispatch=None,
            )
        )
        rv = score(t)
        assert rv["metrics"]["accuracy"] == 0 and rv["metrics"]["focus"] < 1
    print(
        "Verified node removals, direct edges and damaged evidence:",
        len(keys),
        len(edges),
    )
