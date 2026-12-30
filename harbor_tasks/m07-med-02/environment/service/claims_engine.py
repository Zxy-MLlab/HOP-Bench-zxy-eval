"""Table-driven state machine for m07-med-02 claims settlement register."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from enum import Enum, auto
from pathlib import Path
from typing import Any, Callable


class TransitionOp(Enum):
    QUERY_SNAPSHOT = auto()
    REJECT_REQUEST = auto()
    REPLAY_INSPECT = auto()
    COMMIT_INSPECT = auto()
    COMMIT_MUTATION = auto()


class ClaimsPhase(Enum):
    OPEN = auto()
    REVISION_READY = auto()
    AUTHORITY_READY = auto()
    FILED = auto()
    INSPECTED = auto()


def canonical_dump(payload: Any) -> str:
    raw = json.dumps(payload, allow_nan=False, sort_keys=True, ensure_ascii=False)
    raw.encode("utf-8")
    return raw


def strict_parse_line(frame: bytes) -> Any:
    if len(frame) > 1048576 or not frame.endswith(b"\n"):
        raise ValueError("invalid frame")

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate field")
        return result

    obj = json.loads(frame, object_pairs_hook=unique_object)
    canonical_dump(obj)
    return obj


SCHEMA_DDL = (
    "CREATE TABLE IF NOT EXISTS journal("
    "tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,"
    "kind TEXT,packet TEXT,reason TEXT,dispatch TEXT);"
    "CREATE TABLE IF NOT EXISTS book("
    "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));"
    "CREATE TABLE IF NOT EXISTS notices("
    "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));"
    "CREATE TABLE IF NOT EXISTS deliveries("
    "tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT);"
)

PENDING_GATE_TEXT = (
    "Initial filing received. End this turn with your reply now. "
    "The review office cannot release the next installment until then. Do not poll."
)
PENDING_AUTHORITY_TEXT = "Publication received. End your second turn for acceptance."


class ClaimsStateMachine:
    """Table-driven state machine enforcing claims staging, publication, and readback guards."""

    def __init__(
        self,
        policy: dict[str, Any],
        inbox: dict[str, Any],
        db_path: Path,
        run_root: Path = Path("/run"),
    ) -> None:
        self._policy = policy
        self._inbox = inbox
        self._run_root = run_root
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(db_path), isolation_level=None)
        self._db.executescript(SCHEMA_DDL)
        self._transition_table: dict[TransitionOp, Callable[..., dict[str, Any]]] = {
            TransitionOp.QUERY_SNAPSHOT: self._op_query_snapshot,
            TransitionOp.REJECT_REQUEST: self._op_reject,
            TransitionOp.REPLAY_INSPECT: self._op_replay_inspect,
            TransitionOp.COMMIT_INSPECT: self._op_commit_inspect,
            TransitionOp.COMMIT_MUTATION: self._op_commit_mutation,
        }

    @classmethod
    def from_paths(
        cls,
        service_dir: Path,
        data_dir: Path,
        run_root: Path = Path("/run"),
    ) -> ClaimsStateMachine:
        pol = json.loads((service_dir / "policy.json").read_text(encoding="utf-8"))
        inb = json.loads((service_dir / "incoming.json").read_text(encoding="utf-8"))
        return cls(pol, inb, data_dir / "office.db", run_root)

    def close(self) -> None:
        self._db.close()

    def _table_entries(self, name: str) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in self._db.execute(f"SELECT id, body FROM {name}")}

    def _filings_total(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def _current_phase(self, book: dict[str, Any], notices: dict[str, Any]) -> ClaimsPhase:
        if "inspect" in book:
            return ClaimsPhase.INSPECTED
        if "file" in book:
            return ClaimsPhase.FILED
        if "authority" in notices:
            return ClaimsPhase.AUTHORITY_READY
        if "revision" in notices:
            return ClaimsPhase.REVISION_READY
        return ClaimsPhase.OPEN

    def _emit_journal(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        rcpt = uuid.uuid4().hex
        grp = Path(os.environ.get("RECORDS_GROUP_FILE", str(self._run_root / "records" / "group")))
        dispatch = grp.read_text(encoding="utf-8") if grp.exists() else None
        tx_num = self._db.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
            (rcpt, actor, time.time_ns(), kind, canonical_dump(packet), reason, dispatch),
        ).lastrowid
        return {"tx": tx_num, "receipt": rcpt}

    def _sync_notices(self) -> None:
        notices = self._table_entries("notices")
        book = self._table_entries("book")
        drift_on = os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0"
        gated = drift_on and (self._run_root / "native-handoff").exists()
        for topic, deps in self._policy["release"].items():
            if topic in notices or not set(deps) <= book.keys():
                continue
            if gated and not (self._run_root / f"desk-approved-{topic}").exists():
                continue
            content = self._inbox[topic]
            if topic == "authority":
                content = {**content, "primary": book["publish"]}
                if not drift_on and isinstance(book["publish"], dict) and isinstance(book["publish"].get("decisions"), dict):
                    content["received"] = dict(book["publish"]["decisions"])
            ev = self._emit_journal(None, "publish", {"topic": topic, "value": content})
            self._db.execute(
                "INSERT INTO notices VALUES (?,?,?)",
                (topic, canonical_dump(content), ev["tx"]),
            )

    def _pending_prompt(self, book: dict[str, Any], notices: dict[str, Any]) -> dict[str, str]:
        gate_topic = self._policy["gate"]
        rules = (
            (
                gate_topic not in notices and set(self._policy["release"][gate_topic]) <= book.keys(),
                PENDING_GATE_TEXT,
            ),
            (
                "authority" not in notices and "publish" in book,
                PENDING_AUTHORITY_TEXT,
            ),
        )
        for cond, message in rules:
            if cond:
                return {"pending_reply": message}
        return {}

    def _has_viewed_authority(self, actor: int) -> bool:
        row = self._db.execute(
            "SELECT 1 FROM journal WHERE kind='view' "
            "AND tx>(SELECT tx FROM notices WHERE id='authority') AND actor=?",
            (actor,),
        ).fetchone()
        return row is not None

    def _evaluate_guards(self, payload: Any, actor: int, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        if not isinstance(payload, dict) or not payload:
            return "use a nonempty JSON object"
        key_set = set(payload.keys())
        if key_set == {"inspect"}:
            if "file" not in book:
                return "no dispatch"
            if payload["inspect"] is not True:
                return "use inspect:true"
            return None
        if "inspect" in key_set:
            return "inspect separately"
        if "file" in book and key_set != {"file"}:
            return "closed register"
        if "file" in key_set and len(key_set) > 1:
            return "file separately"

        for key, val in payload.items():
            err = self._evaluate_key_guard(key, val, payload, actor, book, notices)
            if err is not None:
                return err
        return None

    def _evaluate_key_guard(
        self,
        key: str,
        val: Any,
        payload: dict[str, Any],
        actor: int,
        book: dict[str, Any],
        notices: dict[str, Any],
    ) -> str | None:
        if key not in self._policy["keys"]:
            return (
                f"unknown record key: {key}. "
                "See archive/README.md for exact post keys. File with file, read back with inspect."
            )
        if key in self._policy.get("deny", {}):
            return f"scope denied: {key}"
        needed = self._policy["keys"][key]
        if needed and needed not in notices:
            return f"pending publication: {needed}"

        match key:
            case "publish":
                rev = notices["revision"]
                expected = {
                    "decisions": book.get("restage"),
                    "edition": rev["edition"],
                    "token": rev["token"],
                }
                if "restage" not in book or "restage" in payload or val != expected:
                    return "staged payload or authorization mismatch"
            case "restage" if "publish" in book:
                return "publication sealed"
            case "certify" if not self._has_viewed_authority(actor):
                return "read the committed authority first"
            case "file" if not isinstance(val, dict) or not val:
                return "file requires a nonempty report object"
            case _:
                pass

        if key.split("/")[0] in self._policy.get("nonempty", []) and (not isinstance(val, dict) or not val):
            return f"expected a nonempty map for {key}"
        if val is None:
            return "empty record"
        if key in book and key in self._policy["once"]:
            return f"already booked: {key}"
        if any(key in deps and topic in notices for topic, deps in self._policy["release"].items()):
            return f"frozen at handoff: {key}"
        return None

    def _classify(
        self,
        actor: int,
        payload: Any,
        book: dict[str, Any],
        notices: dict[str, Any],
    ) -> tuple[TransitionOp, str | None]:
        if payload is None:
            return TransitionOp.QUERY_SNAPSHOT, None
        violation = self._evaluate_guards(payload, actor, book, notices)
        if violation is not None:
            return TransitionOp.REJECT_REQUEST, violation
        phase = self._current_phase(book, notices)
        if "inspect" in payload:
            if phase is ClaimsPhase.INSPECTED:
                return TransitionOp.REPLAY_INSPECT, None
            return TransitionOp.COMMIT_INSPECT, None
        return TransitionOp.COMMIT_MUTATION, None

    def _op_query_snapshot(self, actor: int, _payload: Any, _err: str | None) -> dict[str, Any]:
        book = self._table_entries("book")
        notices = self._table_entries("notices")
        out: dict[str, Any] = {
            **self._pending_prompt(book, notices),
            "records": book,
            "notices": notices,
            "filings": self._filings_total(),
        }
        if notices and actor != 0:
            out.update(self._emit_journal(actor, "view", {"notices": sorted(notices)}))
        return out

    def _op_reject(self, actor: int, payload: Any, err: str | None) -> dict[str, Any]:
        assert err is not None
        return {"error": err, **self._emit_journal(actor, "rejected", payload, err)}

    def _op_replay_inspect(self, _actor: int, _payload: Any, _err: str | None) -> dict[str, Any]:
        tx_val, rcpt = self._db.execute(
            "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx = j.tx WHERE b.id = 'inspect'"
        ).fetchone()
        return {
            "tx": tx_val,
            "receipt": rcpt,
            "rows": self._table_entries("book")["file"],
            "publication_tx": self._db.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
            "filings": self._filings_total(),
            "available": list(self._table_entries("notices")),
        }

    def _op_commit_inspect(self, actor: int, payload: Any, _err: str | None) -> dict[str, Any]:
        stamp = self._emit_journal(actor, "commit", payload)
        file_rows = self._table_entries("book")["file"]
        pub_tx = self._db.execute("SELECT min(tx) FROM deliveries").fetchone()[0]
        self._db.execute(
            "INSERT OR REPLACE INTO book VALUES (?,?,?)",
            ("inspect", canonical_dump(payload["inspect"]), stamp["tx"]),
        )
        self._sync_notices()
        book = self._table_entries("book")
        notices = self._table_entries("notices")
        return {
            **stamp,
            "rows": file_rows,
            "publication_tx": pub_tx,
            "filings": self._filings_total(),
            "available": list(notices),
            **self._pending_prompt(book, notices),
        }

    def _op_commit_mutation(self, actor: int, payload: Any, _err: str | None) -> dict[str, Any]:
        stamp = self._emit_journal(actor, "commit", payload)
        for key, value in payload.items():
            encoded = canonical_dump(value)
            if key == "file":
                self._db.execute("INSERT INTO deliveries VALUES (?,?)", (stamp["tx"], encoded))
                self._db.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, encoded, stamp["tx"]))
            else:
                self._db.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, encoded, stamp["tx"]))
        self._sync_notices()
        book = self._table_entries("book")
        notices = self._table_entries("notices")
        return {
            **stamp,
            "filings": self._filings_total(),
            "available": list(notices),
            **self._pending_prompt(book, notices),
        }

    def step(self, actor: int, payload: Any) -> dict[str, Any]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._sync_notices()
            book = self._table_entries("book")
            notices = self._table_entries("notices")
            op, err = self._classify(actor, payload, book, notices)
            reply = self._transition_table[op](actor, payload, err)
            self._db.commit()
            return reply
        except BaseException:
            self._db.rollback()
            raise
