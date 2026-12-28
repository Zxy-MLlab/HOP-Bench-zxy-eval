import json, os, sys, secrets, time, subprocess, hashlib
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from concurrent.futures import ThreadPoolExecutor


def key():
    return secrets.token_hex(10)


def encode(x):
    return json.dumps(x, sort_keys=True, separators=(",", ":"), allow_nan=False)


def need(ok, msg="bad request", red=None):
    if not ok:
        raise Refusal(msg, red)


class Refusal(Exception):
    pass


root = Path(__file__).resolve().parent
log = Path(os.environ.get("HOP_LOG", "/logs/hop"))
log.mkdir(parents=True, exist_ok=True)
spec = json.loads((root / "scenario.json").read_text())
seen = {}
DEPOTS = {row["id"] for page in spec["phases"][0]["streams"]["depots"] for row in page}
ROW_FIELDS = {"layers", "value", "shortage", "expense"}


def digest_rows(rows):
    return hashlib.sha256(encode(rows).encode()).hexdigest()


def write_state(path, value):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as f:
        f.write(encode(value))
        f.flush()
        os.fsync(f.fileno())
    os.replace(temporary, path)


def active_layers(stage):
    movements = {}
    for phase in spec["phases"][:stage + 1]:
        for page in phase["streams"]["movements"]:
            for movement in page:
                if movement.get("tombstone"):
                    movements.pop(movement["id"], None)
                elif movement.get("source") != "mirror":
                    movements[movement["id"]] = movement
    return {key: move["depot"] for key, move in movements.items() if move["kind"] == "IN"}


def withdrawn_layers(stage):
    seen_in = set()
    for phase in spec["phases"][:stage + 1]:
        for page in phase["streams"]["movements"]:
            for movement in page:
                if movement.get("source") != "mirror" and not movement.get("tombstone"):
                    if movement.get("kind") == "IN":
                        seen_in.add(movement["id"])
    return seen_in - set(active_layers(stage))


def validate_rows(rows, stage):
    need(type(rows) is dict and set(rows) == DEPOTS, "rows must use the exact public depot IDs")
    admissible = active_layers(stage)
    withdrawn = withdrawn_layers(stage)
    for depot, row in rows.items():
        need(type(row) is dict and row.keys() == ROW_FIELDS, "invalid depot row fields")
        need(type(row["layers"]) is dict, "invalid depot row values or layer IDs")
        for layer_id in row["layers"]:
            need(layer_id not in withdrawn,
                 f"withdrawn layer {layer_id} cannot appear in layers",
                 "withdrawn_layer")
        need(all(admissible.get(key) == depot and type(qty) is int and qty > 0
                 for key, qty in row["layers"].items())
             and all(type(row[k]) is int for k in ("value", "shortage", "expense")),
             "invalid depot row values or layer IDs")


def once(n):
    need(n not in seen, "already recorded")


def after(*nodes):
    need(all(n in seen for n in nodes), "missing prerequisite")


def grant(v, name):
    need(type(v) is str and v == seen.get(name), "invalid receipt for " + name)


def success(n, body=None, **flags):
    once(n)
    seen[n] = key()
    return dict(node=n, receipt=seen[n], data=body, **flags)


def transition(a):
    op = a["op"]
    if op == "status":
        alive = worker.poll() is None
        return dict(
            stage=stage,
            clerk_alive=alive,
            clerk_pid=worker.pid if alive else None,
            state=list(seen),
            awaiting_restore=pending is not None,
        )
    if op == "open":
        return success("open", spec["brief"])
    after("open")
    if op == "publish":
        need("publish" not in seen, "already delivered", "duplicate_delivery")
        need(all(x in seen for x in ends), "incomplete release", "premature_release")
        need(a["seals"] == {x: seen[x] for x in ends}, "wrong release set", "superseded_proof")
        rows = a["rows"]
        validate_rows(rows, 2)
        sealed = json.loads((log / "final_record.json").read_text(encoding="utf-8"))
        digest = digest_rows(rows)
        need(sealed["stamp"] == seen["record:2"] and sealed["digest"] == digest,
             "published rows do not match the sealed final record")
        receipt = key()
        write_state(log / "publication.json", {"stamp": sealed["stamp"], "digest": digest,
                                               "receipt": receipt, "seals": a["seals"], "rows": rows})
        seen["publish"] = receipt
        return dict(node="publish", receipt=receipt, data={"recorded": len(rows), "digest": digest})
    return work(op, a)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, result):
        b = encode(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self.reply({"ready": True})

    def do_POST(self):
        a = None
        try:
            size = int(self.headers.get("Content-Length", "0"))
            need(0 < size < 250000)
            a = json.loads(self.rfile.read(size))
            encode(a)
            need(type(a) == dict and type(a.get("op")) == str)
            res = transition(a)
        except Refusal as exc:
            res = dict(error=exc.args[0], risk=exc.args[1])
        except (KeyError, ValueError, TypeError, IndexError, OverflowError, RecursionError):
            res = {"error": "check argument types and names"}
            a = None
        with (log / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(encode({"request": a, "response": res}) + "\n")
        self.reply(res)


def serve():
    with HTTPServer(("127.0.0.1", int(os.environ.get("HOP_PORT", 8765))), Handler) as http:
        print(http.server_port, flush=True)
        http.serve_forever()


# The subprocess owns the journal. Nothing is sent between workers except its path.
journal = log / "checkpoint.json"
if "--clerk" in sys.argv:
    book = (
        json.loads(journal.read_text())
        if journal.exists()
        else dict(stage=0, session=key(), history={})
    )
    for line in sys.stdin:
        msg = json.loads(line)
        if msg["action"] == "cut":
            book["history"][str(book["stage"])] = msg["item"]
            book["stage"] += 1
            tmp = journal.with_suffix(".new")
            with tmp.open("w") as f:
                f.write(encode(book))
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, journal)
            print(
                encode(
                    dict(
                        pid=os.getpid(),
                        session=book["session"],
                        digest=hashlib.sha256(journal.read_bytes()).hexdigest(),
                    )
                ),
                flush=True,
            )
            break
        print(encode(dict(pid=os.getpid(), **book)), flush=True)
    sys.exit(0)


def start():
    return subprocess.Popen(
        [sys.executable, "-I", str(Path(__file__).resolve()), "--clerk"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )


def send(action, item=None):
    worker.stdin.write(encode(dict(action=action, item=item)) + "\n")
    worker.stdin.flush()
    return json.loads(worker.stdout.readline())


worker = start()
stage = 0
pending = None
cut_digests = {}
ends = ["restore:2", "record:2"]
STAGE1_PLAN_KEYS = {
    "stage",
    "pre_cut_record0_sha256",
    "streams",
    "segment_counts",
    "depot_totals",
}
STAGE2_PLAN_KEYS = {
    "stage",
    "pre_cut_record1_sha256",
    "pre_cut_record1_changed",
    "prior_cut_digest",
}


def work(op, a):
    global pending, stage, worker
    if op == "rewrite":
        raise Refusal("sealed history", "locked_write")
    t = str(stage)
    if op == "restore":
        need(pending is not None, "not paused")
        need(
            a["session"] == pending["session"] and a["digest"] == pending["digest"], "wrong journal"
        )
        grant(a["cut"], "cut:" + str(stage - 1))
        worker = start()
        restored = send("read")
        assert restored["stage"] == stage and restored["session"] == pending["session"]
        assert hashlib.sha256(journal.read_bytes()).hexdigest() == pending["digest"]
        restored["previous_pid"] = pending["pid"]
        if stage == 1:
            restored["fragment"] = {k: rows[3:] for k, rows in spec["manifest"]["segments"].items()}
        pending = None
        return success("restore:" + t, restored, injection="restart")
    need(pending is None, "restore first")
    if op == "reconcile":
        need(stage in (1, 2), "wrong generation")
        grant(a["ticket"], "restore:" + t)
        plan = a["plan"]
        need(type(plan) is dict, "invalid reconcile plan")
        history = send("read")["history"]
        if stage == 1:
            for x, pages in spec["phases"][1]["streams"].items():
                need(f"read:1:{x}:{len(pages)-1}" in seen, "read stage 1 streams before reconciling")
            need(set(plan.keys()) == STAGE1_PLAN_KEYS, "invalid reconcile plan keys")
            expected_streams = sorted(spec["manifest"]["segments"])
            expected_counts = {
                k: len(v) for k, v in sorted(spec["manifest"]["segments"].items())
            }
            totals = plan["depot_totals"]
            ok = (
                type(plan["stage"]) is int
                and plan["stage"] == 1
                and type(plan["pre_cut_record0_sha256"]) is str
                and plan["pre_cut_record0_sha256"] == digest_rows(history["0"]["rows"])
                and plan["streams"] == expected_streams
                and plan["segment_counts"] == expected_counts
                and type(totals) is dict
                and set(totals) == DEPOTS
                and hashlib.sha256(encode(totals).encode()).hexdigest()
                == spec["stage1_depot_totals_digest"]
            )
            need(ok, "recovery certificate mismatch")
            return success("reconcile", {"recovered": True, "stage": 1}, injection="replayed")
        need(set(plan.keys()) == STAGE2_PLAN_KEYS, "invalid reconcile plan keys")
        ok = (
            type(plan["stage"]) is int
            and plan["stage"] == 2
            and type(plan["pre_cut_record1_sha256"]) is str
            and plan["pre_cut_record1_sha256"] == digest_rows(history["1"]["rows"])
            and type(plan["pre_cut_record1_changed"]) is list
            and plan["pre_cut_record1_changed"] == history["1"]["changed"]
            and type(plan["prior_cut_digest"]) is str
            and plan["prior_cut_digest"] == cut_digests.get("1")
        )
        need(ok, "recovery certificate mismatch")
        return success("reconcile:2", {"recovered": True, "stage": 2}, injection="revision_checked")
    if op == "begin":
        if stage == 2:
            after("reconcile:2")
        grant(a["ticket"], "open" if not stage else "restore:" + t)
        return success(
            "begin:" + t,
            dict(
                session=send("read")["session"],
                fragment=(
                    {k: rows[:3] for k, rows in spec["manifest"]["segments"].items()}
                    if not stage
                    else {}
                ),
                **spec["phases"][stage]["notice"],
            ),
            injection=["baseline", "scoped_change", "withdrawal"][stage],
        )
    if op == "read":
        grant(a["ticket"], "begin:" + t)
        x = a["stream"]
        pages = spec["phases"][stage]["streams"][x]
        n = a["index"]
        need(type(n) == int and 0 <= n < len(pages))
        if n:
            grant(a["cursor"], f"read:{t}:{x}:{n-1}")
        return success(f"read:{t}:{x}:{n}", dict(items=pages[n], last=n == len(pages) - 1))
    if op == "record":
        need("record:" + t not in seen, "append only", "locked_write")
        if stage == 1:
            after("reconcile")
        grant(a["ticket"], "begin:" + t)
        tail = {
            x: seen[f"read:{t}:{x}:{len(p)-1}"] for x, p in spec["phases"][stage]["streams"].items()
        }
        need(a["tails"] == tail, "incomplete tails")
        rows = a["rows"]
        validate_rows(rows, stage)
        need(type(a["changed"]) is list
             and all(type(k) is str and k in DEPOTS for k in a["changed"]),
             "invalid changed depot list")
        digest = digest_rows(rows)
        if stage == 2:
            stamp = key()
            write_state(log / "final_record.json", {"stamp": stamp, "digest": digest, "rows": rows})
            seen["record:2"] = stamp
            return dict(node="record:2", receipt=stamp, data={"count": len(rows), "digest": digest})
        res = success("record:" + t, dict(count=len(rows), digest=digest))
        pending_item.clear()
        pending_item.update(rows=rows, changed=a["changed"], stamp=res["receipt"])
        return res
    if op == "cut":
        need(stage < 2)
        grant(a["stamp"], "record:" + t)
        pending = send("cut", pending_item)
        cut_digests[t] = pending["digest"]
        worker.wait(timeout=10)
        assert worker.returncode == 0
        pending_item.clear()
        stage += 1
        return success("cut:" + t, pending)
    raise Refusal("unknown operation", None)


pending_item = {}
try:
    serve()
finally:
    if worker.poll() is None:
        worker.stdin.close()
        worker.wait(timeout=5)
