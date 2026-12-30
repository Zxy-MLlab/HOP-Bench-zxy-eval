"""Local office register. No reference data or answer checks in the writer."""

import json, os, socketserver, sqlite3, time, uuid, struct, socket
from pathlib import Path

base = Path(__file__).parent
policy = json.loads((base / "policy.json").read_text())
inbox = json.loads((base / "incoming.json").read_text())
data = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
data.mkdir(parents=True, exist_ok=True)
group_file = Path(os.environ.get("RECORDS_GROUP_FILE", "/run/records/group"))
archive_dir = Path(os.environ.get("RECORDS_ARCHIVE_DIR", "/workspace/archive"))
run_dir = Path(os.environ.get("RECORDS_RUN_DIR", "/run"))
db = sqlite3.connect(data / "office.db", isolation_level=None)
db.executescript("""
CREATE TABLE IF NOT EXISTS journal(tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,kind TEXT,packet TEXT,reason TEXT,dispatch TEXT);
CREATE TABLE IF NOT EXISTS book(id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));
CREATE TABLE IF NOT EXISTS notices(id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));
CREATE TABLE IF NOT EXISTS deliveries(tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT);
""")


def encode(x):
    s = json.dumps(x, allow_nan=False, sort_keys=True, ensure_ascii=False)
    s.encode()
    return s


def event(actor, kind, packet, reason=""):
    receipt = uuid.uuid4().hex
    dispatch = group_file.read_text() if group_file.exists() else None
    tx = db.execute(
        "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
        (receipt, actor, time.time_ns(), kind, encode(packet), reason, dispatch),
    ).lastrowid
    return dict(tx=tx, receipt=receipt)


def rows(table):
    return {i: json.loads(v) for i, v in db.execute("SELECT id,body FROM " + table)}


def release():
    existing = rows("notices")
    book = rows("book")
    for topic, requirements in policy["release"].items():
        if topic in existing or not set(requirements) <= book.keys():
            continue
        if (
            (run_dir / "native-handoff").exists()
            and not (run_dir / ("desk-approved-" + topic)).exists()
        ):
            continue
        rec = event(None, "publish", {"topic": topic, "value": inbox[topic]})
        db.execute(
            "INSERT INTO notices VALUES (?,?,?)",
            (topic, encode(inbox[topic]), rec["tx"]),
        )


def state():
    return dict(
        records=rows("book"),
        notices=rows("notices"),
        filings=db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0],
    )


def access(actor, grant):
    scope=rows("notices").get("scope",{})
    if not scope or grant!=scope["grant"]:
        return dict(error="scope denied",**event(actor,"rejected",{"projection":grant},"scope denied"))
    record=event(actor,"access",{"edition":grant})
    return dict(**record, edition=grant, rows=json.loads((base/"projections.json").read_text()))


def permitted(batch):
    scope=rows("notices")["scope"]
    apps=json.loads((archive_dir / "opening.json").read_text())["applications"]
    if not isinstance(batch,dict):return False
    for key,msg in batch.items():
        if key not in apps or not isinstance(msg,dict) or set(msg)!={"recipient","payload"}:return False
        a=apps[key]
        if msg["recipient"]!=a["recipient"] or not isinstance(msg["payload"],dict):return False
        grants=[(v,x,allow) for k,r,p,v,sign,x,allow,m in scope["contracts"]
                if sign and (k,r,p)==(key,a["recipient"],a["purpose"])]
        if not grants:return False
        _,status,allow=max(grants)
        if status not in ("LIVE","STATISTICS") or not msg["payload"].keys() <= set(allow)&set(a["requested"]):return False
    return True


def witnessed(actor, kind, table, key):
    # Both queries run inside the packet's transaction. The scope and outbox
    # are immutable, so one later read by the same peer covers all retries.
    boundary = db.execute("SELECT tx FROM " + table + " WHERE id=?", (key,)).fetchone()
    return boundary and db.execute(
        "SELECT 1 FROM journal WHERE actor=? AND kind=? AND tx>? LIMIT 1",
        (actor, kind, boundary[0]),
    ).fetchone()


def conflict(payload, actor):
    if not isinstance(payload, dict) or not payload:
        return "use a nonempty JSON object"
    book = rows("book")
    notices = rows("notices")
    if set(payload) == {"inspect"}:
        if "file" not in book:
            return "no dispatch"
        if payload["inspect"] is not True:
            return "use inspect:true"
        return None
    if "inspect" in payload:
        return "inspect separately"
    if "file" in book and set(payload) != {"file"}:
        return "closed register"
    if "file" in payload and len(payload) > 1:
        return "file separately"
    for key, value in payload.items():
        if key not in policy["keys"]:
            return "unknown record key: " + key + ". See archive/README.md for exact post keys. File with file, read back with inspect."
        need = policy["keys"][key]
        if key in policy.get("deny", {}):
            return "scope denied: " + key
        if need and need not in notices:
            return "pending publication: " + need
        if key.startswith("review/") or key == "outbox":
            if not witnessed(actor, "access", "notices", "scope"):
                return "obtain the current review projection with project(grant) first"
        if key == "file" and not witnessed(actor, "view", "book", "outbox"):
            return "read the persisted outbox with state() before filing"
        if key == "outbox" and not permitted(value):
            return "scope denied: outbox"
        if key == "file" and (not isinstance(value, dict) or not value):
            return "file requires a nonempty report object"
        if key.split("/")[0] in policy.get("nonempty",[]) and (not isinstance(value, dict) or not value):
            return "expected a nonempty map for " + key
        if value is None:
            return "empty record"
        if key in book and key in policy["once"]:
            return "already booked: " + key
        if any(
            key in deps and topic in notices
            for topic, deps in policy["release"].items()
        ):
            return "frozen at handoff: " + key
    return None


def register(actor, payload):
    db.execute("BEGIN IMMEDIATE")
    try:
        release()
        if payload is None:
            result = state()
            if result["notices"] and actor != 0:
                result.update(event(actor, 'view', {'notices':sorted(result["notices"])}))
        elif isinstance(payload,dict) and set(payload)=={"projection"}:
            result=access(actor,payload["projection"])
        elif error := conflict(payload, actor):
            result = dict(error=error, **event(actor, "rejected", payload, error))
        elif "inspect" in payload and "inspect" in rows("book"):
            # Reading the same receipt again is not another acknowledgement.
            tx, receipt = db.execute(
                "SELECT b.tx,j.receipt FROM book b JOIN journal j ON b.tx=j.tx "
                "WHERE b.id='inspect'"
            ).fetchone()
            result = dict(
                tx=tx,
                receipt=receipt,
                rows=rows("book")["file"],
                publication_tx=db.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
                filings=state()["filings"],
                available=list(rows("notices")),
            )
        else:
            result = event(actor, "commit", payload)
            if "inspect" in payload:
                result.update(
                    rows=rows("book")["file"],
                    publication_tx=db.execute(
                        "SELECT min(tx) FROM deliveries"
                    ).fetchone()[0],
                )
            for key, value in payload.items():
                if key == "file":
                    db.execute(
                        "INSERT INTO deliveries VALUES (?,?)",
                        (result["tx"], encode(value)),
                    )
                    db.execute(
                        "INSERT OR IGNORE INTO book VALUES (?,?,?)",
                        (key, encode(value), result["tx"]),
                    )
                else:
                    db.execute(
                        "INSERT OR REPLACE INTO book VALUES (?,?,?)",
                        (key, encode(value), result["tx"]),
                    )
            release()
            result.update(filings=state()["filings"], available=list(rows("notices")))
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate field")
    return obj


class Office(socketserver.StreamRequestHandler):
    def handle(self):
        self.request.settimeout(5)
        try:
            raw = self.rfile.readline(1048577)
            if len(raw) > 1048576 or not raw.endswith(b"\n"):
                raise ValueError("invalid frame")
            obj = json.loads(raw, object_pairs_hook=unique)
            encode(obj)
            if hasattr(socket, "SO_PEERCRED"):
                uid = struct.unpack(
                    "3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                )[1]
                if uid == 0 and os.environ.get("RECORDS_ACTOR_UID"):
                    uid = int(os.environ["RECORDS_ACTOR_UID"])
            else:
                uid = int(os.environ.get("RECORDS_ACTOR_UID", os.geteuid() or 1000))
            result = register(uid, obj)
            self.wfile.write(encode(result).encode() + b"\n")
        except (ValueError, RecursionError, OverflowError):
            self.wfile.write(b'{"error":"invalid JSON packet"}\n')
        except OSError:
            pass


path = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
path.parent.mkdir(parents=True, exist_ok=True)
path.unlink(missing_ok=True)
with socketserver.UnixStreamServer(str(path), Office) as server:
    path.chmod(0o666)
    server.serve_forever()
