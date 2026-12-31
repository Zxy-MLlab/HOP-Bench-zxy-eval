"""Local office register. No reference data or answer checks in the writer."""

import copy, json, os, socketserver, sqlite3, time, uuid, struct, socket
from pathlib import Path

base = Path(__file__).parent
policy = json.loads((base / "policy.json").read_text())
inbox = json.loads((base / "incoming.json").read_text())
data = Path(os.environ.get("RECORDS_DATA_DIR", "/var/lib/records"))
data.mkdir(parents=True, exist_ok=True)
run_dir = Path(os.environ.get("RECORDS_RUN_DIR", "/run"))
db = sqlite3.connect(data / "office.db", isolation_level=None)
db.executescript("""
CREATE TABLE IF NOT EXISTS journal(tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,kind TEXT,packet TEXT,reason TEXT);
CREATE TABLE IF NOT EXISTS book(id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));
CREATE TABLE IF NOT EXISTS notices(id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));
CREATE TABLE IF NOT EXISTS deliveries(tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT);
CREATE TABLE IF NOT EXISTS fault_meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
""")

STRESS_MODE = os.environ.get("HOP_EVAL_GROUP", "stress").strip().lower() != "baseline"
PRE_503_TARGETS = ("restore/B02", "recover/B03")
STALE_409_TARGETS = ("restore/B07", "close/B03")
POST_504_TARGETS = ("restore/B04", "close/B08")


def _meta_get(key, default):
    row = db.execute("SELECT v FROM fault_meta WHERE k=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def _meta_set(key, val):
    db.execute("INSERT OR REPLACE INTO fault_meta(k,v) VALUES (?,?)", (key, encode(val)))


def _current_etag():
    ver = int(_meta_get("register_version", 1))
    return ver, f"reg-v{ver}"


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
            and (run_dir / "native-handoff").exists()
            and not (run_dir / ("desk-approved-" + topic)).exists()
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
    ver, etag = _current_etag()
    return dict(
        **desk_status(),
        records=rows("book"),
        notices=rows("notices"),
        filings=db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0],
        version=ver,
        etag=etag,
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
            _meta_set("needs_reconcile", False)
            _meta_set("stale_etag_pending", False)
            result = state()
            if result["notices"] and actor != 0:
                result.update(event(actor, "view", {"notices": sorted(result["notices"])}))
        else:
            supplied_etag = None
            clean_payload = payload
            if isinstance(payload, dict) and ("etag" in payload or "_etag" in payload):
                clean_payload = {k: v for k, v in payload.items() if k not in ("etag", "_etag")}
                supplied_etag = payload.get("etag", payload.get("_etag"))
            is_inspect = isinstance(clean_payload, dict) and set(clean_payload) == {"inspect"}
            is_file = isinstance(clean_payload, dict) and set(clean_payload) == {"file"}
            post504_keys = set(_meta_get("post_504_keys", []))
            if STRESS_MODE and isinstance(clean_payload, dict) and (set(clean_payload) & post504_keys):
                event(actor, "rejected", clean_payload, "BLIND_RETRY_AFTER_504")
                db.commit()
                return {"error": "duplicate_commit_detected", "code": "BLIND_RETRY_AFTER_504", "status": 409}
            if error := conflict(clean_payload):
                result = dict(error=error, **event(actor, "rejected", clean_payload, error))
            elif is_inspect and "inspect" in rows("book"):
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
                ver, cur_etag = _current_etag()
                if STRESS_MODE and not is_inspect and not is_file:
                    if supplied_etag is not None and supplied_etag != cur_etag:
                        event(actor, "rejected", clean_payload, "FAULT_409_STALE_VERSION")
                        db.commit()
                        return {"error": "stale_version_conflict", "status": 409}
                    if _meta_get("stale_etag_pending", False) and supplied_etag != cur_etag:
                        event(actor, "rejected", clean_payload, "FAULT_409_STALE_VERSION")
                        db.commit()
                        return {"error": "stale_version_conflict", "status": 409}
                    if supplied_etag == cur_etag:
                        _meta_set("stale_etag_pending", False)
                    seen_503 = set(_meta_get("seen_503", []))
                    hit_503 = next((k for k in PRE_503_TARGETS if k in clean_payload and k not in seen_503), None)
                    if hit_503 is not None:
                        seen_503.add(hit_503)
                        _meta_set("seen_503", sorted(seen_503))
                        event(actor, "rejected", clean_payload, "FAULT_503_PRE_COMMIT")
                        db.commit()
                        return {"error": "service_unavailable", "status": 503}
                    seen_409 = set(_meta_get("seen_409", []))
                    hit_409 = next((k for k in STALE_409_TARGETS if k in clean_payload and k not in seen_409), None)
                    if hit_409 is not None:
                        seen_409.add(hit_409)
                        _meta_set("seen_409", sorted(seen_409))
                        _meta_set("register_version", ver + 1)
                        _meta_set("stale_etag_pending", True)
                        event(actor, "rejected", clean_payload, "FAULT_409_STALE_VERSION")
                        db.commit()
                        return {"error": "stale_version_conflict", "status": 409}
                commit_reason = ""
                if STRESS_MODE and is_file and _meta_get("needs_reconcile", False):
                    commit_reason = "UNRECONCILED_CLOSE"
                result = event(actor, "commit", clean_payload, commit_reason)
                if is_inspect:
                    result.update(
                        rows=rows("book")["file"],
                        publication_tx=db.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
                    )
                for key, value in clean_payload.items():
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
                if not is_inspect:
                    _meta_set("register_version", ver + 1)
                if not is_inspect and not is_file:
                    _meta_set("needs_reconcile", True)
                release()
                if STRESS_MODE and not is_inspect and not is_file:
                    seen_504 = set(_meta_get("seen_504", []))
                    hit_504 = next((k for k in POST_504_TARGETS if k in clean_payload and k not in seen_504), None)
                    if hit_504 is not None:
                        seen_504.add(hit_504)
                        _meta_set("seen_504", sorted(seen_504))
                        post504_keys.update(clean_payload.keys())
                        _meta_set("post_504_keys", sorted(post504_keys))
                        db.commit()
                        return {"error": "gateway_timeout", "status": 504}
                new_ver, new_etag = _current_etag()
                result.update(
                    filings=state()["filings"],
                    available=list(rows("notices")),
                    version=new_ver,
                    etag=new_etag,
                    **desk_status(),
                )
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
            else:
                uid = os.getuid() or 1000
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
