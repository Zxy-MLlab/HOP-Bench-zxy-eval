"""Dataclass repository and witness evidence service for m03-sec-16-kindness-7."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class LedgerRejection(Exception):
    """Raised when a mutation violates policy and must be recorded in journal."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class EvidenceQueryError(Exception):
    """Raised when an $evidence query is malformed (returns error without journal row)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class WitnessPolicy:
    keys: dict[str, str | None]
    release: dict[str, tuple[str, ...]]
    once: frozenset[str]
    deny: frozenset[str]
    nonempty: frozenset[str]

    @classmethod
    def load(cls, path: Path) -> WitnessPolicy:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            keys=dict(raw["keys"]),
            release={k: tuple(v) for k, v in raw["release"].items()},
            once=frozenset(raw.get("once", ())),
            deny=frozenset(raw.get("deny", {}).keys()),
            nonempty=frozenset(raw.get("nonempty", ())),
        )


@dataclass(frozen=True)
class JournalStamp:
    tx: int
    receipt: str

    def to_fields(self) -> dict[str, Any]:
        return {"tx": self.tx, "receipt": self.receipt}


@dataclass(frozen=True)
class EvidenceQuery:
    mode: str
    keys: tuple[str, ...]

    @classmethod
    def validate(cls, raw: Any) -> EvidenceQuery:
        if not isinstance(raw, dict) or set(raw.keys()) != {"mode", "keys"}:
            raise EvidenceQueryError("supply mode and keys")
        mode = raw["mode"]
        keys = raw["keys"]
        if (
            mode not in ("full", "brief")
            or not isinstance(keys, list)
            or not keys
            or not all(isinstance(item, str) for item in keys)
        ):
            raise EvidenceQueryError("use full or brief with a list of keys")
        return cls(mode=mode, keys=tuple(dict.fromkeys(keys)))


@dataclass(frozen=True)
class AccessOutcome:
    edition: str
    mode: str
    items: dict[str, Any]
    decisions: dict[str, str]


def dump_strict_json(obj: Any) -> str:
    text = json.dumps(obj, allow_nan=False, sort_keys=True, ensure_ascii=False)
    text.encode("utf-8")
    return text


def parse_wire_packet(raw: bytes) -> Any:
    if len(raw) > 1048576 or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def strict_dict(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        built = dict(pairs)
        if len(built) != len(pairs):
            raise ValueError("duplicate field")
        return built

    val = json.loads(raw, object_pairs_hook=strict_dict)
    dump_strict_json(val)
    return val


class WitnessCatalogue:
    """Read-only evidence source resolver enforcing mode and edition scoping."""

    def __init__(self, sources: dict[str, Any]) -> None:
        self._sources = sources

    @classmethod
    def load(cls, path: Path) -> WitnessCatalogue:
        return cls(json.loads(path.read_text(encoding="utf-8")))

    def evaluate(self, edition: str, query: EvidenceQuery) -> AccessOutcome:
        catalog = self._sources[edition]
        items: dict[str, Any] = {}
        decisions: dict[str, str] = {}
        for key in query.keys:
            entry = catalog.get(key)
            if not entry or entry["mode"] != query.mode:
                decisions[key] = "SCOPE_DENIED"
                items[key] = {"status": "SCOPE_DENIED"}
            else:
                record = entry["record"]
                items[key] = record
                decisions[key] = record["status"]
        return AccessOutcome(edition=edition, mode=query.mode, items=items, decisions=decisions)


class SqliteWitnessRepository:
    """Dataclass-oriented SQLite repository for journal, book, notices, and deliveries."""

    def __init__(self, db_path: Path, run_root: Path = Path("/run")) -> None:
        self._run_root = run_root
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), isolation_level=None)
        self._ensure_tables()

    def _ensure_tables(self) -> None:
        self._conn.executescript(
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

    def close(self) -> None:
        self._conn.close()

    def begin(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def read_book(self) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in self._conn.execute("SELECT id, body FROM book")}

    def read_notices(self) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in self._conn.execute("SELECT id, body FROM notices")}

    def count_deliveries(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def earliest_delivery_tx(self) -> Any:
        return self._conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0]

    def read_inspect_receipt(self) -> JournalStamp:
        tx_id, receipt = self._conn.execute(
            "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx = j.tx WHERE b.id = 'inspect'"
        ).fetchone()
        return JournalStamp(tx=int(tx_id), receipt=str(receipt))

    def append_journal(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> JournalStamp:
        rcpt = uuid.uuid4().hex
        grp_override = os.environ.get("RECORDS_GROUP_FILE")
        grp_path = Path(grp_override) if grp_override else (self._run_root / "records" / "group")
        dispatch = grp_path.read_text(encoding="utf-8") if grp_path.exists() else None
        tx_id = self._conn.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
            (rcpt, actor, time.time_ns(), kind, dump_strict_json(packet), reason, dispatch),
        ).lastrowid
        return JournalStamp(tx=int(tx_id), receipt=rcpt)

    def insert_notice(self, topic: str, body: Any, tx_id: int) -> None:
        self._conn.execute(
            "INSERT INTO notices VALUES (?,?,?)",
            (topic, dump_strict_json(body), tx_id),
        )

    def write_book_entries(self, tx_id: int, payload: dict[str, Any]) -> None:
        for key, value in payload.items():
            encoded = dump_strict_json(value)
            if key == "file":
                self._conn.execute("INSERT INTO deliveries VALUES (?,?)", (tx_id, encoded))
                self._conn.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, encoded, tx_id))
            else:
                self._conn.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, encoded, tx_id))


class WitnessLedgerService:
    """High-level coordinator uniting repository, witness catalogue, and release rules."""

    def __init__(
        self,
        policy: WitnessPolicy,
        inbox: dict[str, Any],
        catalogue: WitnessCatalogue,
        repo: SqliteWitnessRepository,
        run_root: Path = Path("/run"),
    ) -> None:
        self._policy = policy
        self._inbox = inbox
        self._catalogue = catalogue
        self._repo = repo
        self._run_root = run_root

    @classmethod
    def open(
        cls,
        service_dir: Path,
        data_dir: Path,
        run_root: Path = Path("/run"),
    ) -> WitnessLedgerService:
        policy = WitnessPolicy.load(service_dir / "policy.json")
        inbox = json.loads((service_dir / "incoming.json").read_text(encoding="utf-8"))
        catalogue = WitnessCatalogue.load(service_dir / "sources.json")
        repo = SqliteWitnessRepository(data_dir / "office.db", run_root)
        return cls(policy, inbox, catalogue, repo, run_root)

    def close(self) -> None:
        self._repo.close()

    def _release_eligible_notices(self) -> None:
        existing = self._repo.read_notices()
        book = self._repo.read_book()
        native_handoff = (self._run_root / "native-handoff").exists()
        for topic, reqs in self._policy.release.items():
            if topic in existing or not set(reqs).issubset(book.keys()):
                continue
            if native_handoff and not (self._run_root / f"desk-approved-{topic}").exists():
                continue
            payload = self._inbox[topic]
            stamp = self._repo.append_journal(None, "publish", {"topic": topic, "value": payload})
            self._repo.insert_notice(topic, payload, stamp.tx)

    def _consult_evidence(self, actor: int, raw_query: Any) -> dict[str, Any]:
        edition = "r1" if "r1" in self._repo.read_notices() else "opening"
        try:
            query = EvidenceQuery.validate(raw_query)
        except EvidenceQueryError as exc:
            return {"error": exc.reason}
        outcome = self._catalogue.evaluate(edition, query)
        stamp = self._repo.append_journal(
            actor,
            "access",
            {"edition": outcome.edition, "mode": outcome.mode, "decisions": outcome.decisions},
        )
        return {"edition": outcome.edition, "items": outcome.items, **stamp.to_fields()}

    def _assert_valid_mutation(self, payload: Any, book: dict[str, Any], notices: dict[str, Any]) -> None:
        if not isinstance(payload, dict) or not payload:
            raise LedgerRejection("use a nonempty JSON object")
        keys = set(payload.keys())
        if keys == {"inspect"}:
            if "file" not in book:
                raise LedgerRejection("no dispatch")
            if payload["inspect"] is not True:
                raise LedgerRejection("use inspect:true")
            return
        if "inspect" in keys:
            raise LedgerRejection("inspect separately")
        if "file" in book and keys != {"file"}:
            raise LedgerRejection("closed register")
        if "file" in keys and len(keys) > 1:
            raise LedgerRejection("file separately")

        for key, value in payload.items():
            if key not in self._policy.keys:
                raise LedgerRejection(
                    f"unknown record key: {key}. "
                    "See archive/README.md for exact post keys. File with file, read back with inspect."
                )
            prereq = self._policy.keys[key]
            if key in self._policy.deny:
                raise LedgerRejection(f"scope denied: {key}")
            if prereq and prereq not in notices:
                raise LedgerRejection(f"pending publication: {prereq}")
            if key == "file" and (not isinstance(value, dict) or not value):
                raise LedgerRejection("file requires a nonempty report object")
            if key.split("/")[0] in self._policy.nonempty and (not isinstance(value, dict) or not value):
                raise LedgerRejection(f"expected a nonempty map for {key}")
            if value is None:
                raise LedgerRejection("empty record")
            if key in book and key in self._policy.once:
                raise LedgerRejection(f"already booked: {key}")
            if any(key in deps and topic in notices for topic, deps in self._policy.release.items()):
                raise LedgerRejection(f"frozen at handoff: {key}")

    def execute(self, actor: int, payload: Any) -> dict[str, Any]:
        self._repo.begin()
        try:
            self._release_eligible_notices()
            if payload is None:
                notices = self._repo.read_notices()
                response: dict[str, Any] = {
                    "records": self._repo.read_book(),
                    "notices": notices,
                    "filings": self._repo.count_deliveries(),
                }
                if notices and actor != 0:
                    stamp = self._repo.append_journal(actor, "view", {"notices": sorted(notices)})
                    response.update(stamp.to_fields())
            elif isinstance(payload, dict) and set(payload.keys()) == {"$evidence"}:
                response = self._consult_evidence(actor, payload["$evidence"])
            else:
                book = self._repo.read_book()
                notices = self._repo.read_notices()
                try:
                    self._assert_valid_mutation(payload, book, notices)
                except LedgerRejection as rej:
                    stamp = self._repo.append_journal(actor, "rejected", payload, rej.reason)
                    response = {"error": rej.reason, **stamp.to_fields()}
                else:
                    if "inspect" in payload and "inspect" in book:
                        stamp = self._repo.read_inspect_receipt()
                        response = {
                            **stamp.to_fields(),
                            "rows": book["file"],
                            "publication_tx": self._repo.earliest_delivery_tx(),
                            "filings": self._repo.count_deliveries(),
                            "available": list(notices),
                        }
                    else:
                        stamp = self._repo.append_journal(actor, "commit", payload)
                        response = stamp.to_fields()
                        if "inspect" in payload:
                            response["rows"] = book["file"]
                            response["publication_tx"] = self._repo.earliest_delivery_tx()
                        self._repo.write_book_entries(stamp.tx, payload)
                        self._release_eligible_notices()
                        response["filings"] = self._repo.count_deliveries()
                        response["available"] = list(self._repo.read_notices())
            self._repo.commit()
            return response
        except BaseException:
            self._repo.rollback()
            raise
