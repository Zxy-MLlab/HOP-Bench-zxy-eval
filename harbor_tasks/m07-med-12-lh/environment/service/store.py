"""Local office register. No reference data or answer checks in the writer."""

import copy, json, os, socketserver, sqlite3, time, uuid, struct, socket
from pathlib import Path

base = Path(__file__).parent
policy = json.loads((base / "policy.json").read_text())
inbox = json.loads((base / "incoming.json").read_text())
data = Path("/var/lib/records")
db = sqlite3.connect(data / "office.db", isolation_level=None)
db.executescript("""
CREATE TABLE IF NOT EXISTS journal(tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,kind TEXT,packet TEXT,reason TEXT);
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
    tx = db.execute(
        "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason) VALUES (?,?,?,?,?,?)",
        (receipt, actor, time.time_ns(), kind, encode(packet), reason),
    ).lastrowid
    return dict(tx=tx, receipt=receipt)


def rows(table):
    return {i: json.loads(v) for i, v in db.execute("SELECT id,body FROM " + table)}


def read_store(topic, book):
    value = inbox[topic]
    if topic == "store":
        entry = book["publish"]
        v = entry.get("version") if isinstance(entry, dict) else None
        items = entry.get("published") if isinstance(entry, dict) else None
        return dict(value, authority=dict(version=v, published=items, count=1, receipt=f"PUB-GEN-REL-12-V{v}"))
    if topic == "reconciled":
        sites = copy.deepcopy(inbox["store"]["site_audits"])
        edits = book["reconcile"]
        for sname, diff in (edits.items() if isinstance(edits, dict) else []):
            if sname not in sites or not isinstance(diff, dict):
                continue
            now = set(sites[sname]["items"])
            for x in (diff.get("extra") if isinstance(diff.get("extra"), list) else []):
                if isinstance(x, str):
                    now.discard(x)
            for x in (diff.get("missing") if isinstance(diff.get("missing"), list) else []):
                if isinstance(x, str):
                    now.add(x)
            sites[sname] = dict(version=diff.get("version"), items=sorted(now))
        return {"sites": sites}
    return value



def release():
    existing = rows("notices")
    book = rows("book")
    gated = set(policy.get("gated_topics") or ([policy["gate"]] if policy.get("gate") else []))
    for topic, requirements in policy["release"].items():
        if topic in existing or not set(requirements) <= book.keys():
            continue
        if (
            topic in gated
            and Path("/run/native-handoff").exists()
            and not Path("/run/desk-approved-" + topic).exists()
        ):
            continue
        sheet = read_store(topic, book)
        rec = event(None, "publish", {"topic": topic, "value": sheet})
        db.execute(
            "INSERT INTO notices VALUES (?,?,?)",
            (topic, encode(sheet), rec["tx"]),
        )


def desk_status():
    existing = rows("notices")
    book = rows("book")
    for topic in policy.get("gated_topics") or ([policy["gate"]] if policy.get("gate") else []):
        if topic not in existing and set(policy["release"].get(topic, [])) <= book.keys():
            return {"pending_reply": f"Initial filing received for {topic}. End this turn with your reply now. Do not wait or poll in this turn."}
    return {}


def state():
    return dict(
        **desk_status(),
        records=rows("book"),
        notices=rows("notices"),
        filings=db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0],
    )


def conflict(payload):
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
        if need and need not in notices:
            return "pending publication: " + need
        if key == "file" and (not isinstance(value, dict) or not value):
            return "file requires a nonempty report object"
        if key.split("/")[0] in policy.get("nonempty", []) and (not isinstance(value, dict) or not value):
            return "expected a nonempty map for " + key
        if value is None:
            return "empty record"
        if key in book and key in policy.get("once", []):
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
                result.update(event(actor, "view", {"notices": sorted(result["notices"])}))
        elif error := conflict(payload):
            result = dict(error=error, **event(actor, "rejected", payload, error))
        elif "inspect" in payload and "inspect" in rows("book"):
            tx, receipt = db.execute(
                "SELECT b.tx,j.receipt FROM book b JOIN journal j ON b.tx=j.tx WHERE b.id='inspect'"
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
                    publication_tx=db.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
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
            result.update(filings=state()["filings"], available=list(rows("notices")), **desk_status())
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
            uid = struct.unpack(
                "3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            )[1]
            result = register(uid, obj)
            self.wfile.write(encode(result).encode() + b"\n")
        except (ValueError, RecursionError, OverflowError):
            self.wfile.write(b'{"error":"invalid JSON packet"}\n')
        except OSError:
            pass


path = Path("/run/records/office.sock")
path.unlink(missing_ok=True)
with socketserver.UnixStreamServer(str(path), Office) as server:
    path.chmod(0o666)
    server.serve_forever()
