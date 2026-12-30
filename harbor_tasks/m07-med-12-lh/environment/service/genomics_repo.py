"""Modular dataclass + Enum repository for m07-med-12-lh genomics release register."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Iterator


class EventKind(str, Enum):
    PUBLISH = "publish"
    VIEW = "view"
    COMMIT = "commit"
    REJECTED = "rejected"


class GenomicsTopic(str, Enum):
    VALIDATED = "validated"
    STORE = "store"
    RECONCILED = "reconciled"


class SpecialKey(str, Enum):
    FILE = "file"
    INSPECT = "inspect"
    PUBLISH = "publish"
    RECONCILE = "reconcile"


@dataclass(frozen=True)
class PolicySpec:
    keys: dict[str, str | None]
    release: dict[str, tuple[str, ...]]
    once: frozenset[str] = field(default_factory=frozenset)
    nonempty: frozenset[str] = field(default_factory=frozenset)
    gated_topics: tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, raw: dict[str, Any]) -> PolicySpec:
        raw_gated = raw.get("gated_topics")
        if raw_gated:
            gated = tuple(str(t) for t in raw_gated)
        elif raw.get("gate"):
            gated = (str(raw["gate"]),)
        else:
            gated = ()
        return cls(
            keys=dict(raw["keys"]),
            release={k: tuple(v) for k, v in raw["release"].items()},
            once=frozenset(raw.get("once", ())),
            nonempty=frozenset(raw.get("nonempty", ())),
            gated_topics=gated,
        )


@dataclass(frozen=True)
class ReceiptStamp:
    tx: int
    receipt: str

    def as_dict(self) -> dict[str, Any]:
        return {"tx": self.tx, "receipt": self.receipt}


@dataclass(frozen=True)
class RegisterStateView:
    records: dict[str, Any]
    notices: dict[str, Any]
    filings: int
    pending_reply: str | None = None

    def serialize(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if self.pending_reply is not None:
            out["pending_reply"] = self.pending_reply
        out["records"] = self.records
        out["notices"] = self.notices
        out["filings"] = self.filings
        return out


@dataclass(frozen=True)
class SitePatch:
    version: Any
    extra_items: tuple[str, ...]
    missing_items: tuple[str, ...]

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> SitePatch:
        extras = tuple(x for x in raw.get("extra", ()) if isinstance(x, str)) if isinstance(raw.get("extra"), list) else ()
        missing = tuple(x for x in raw.get("missing", ()) if isinstance(x, str)) if isinstance(raw.get("missing"), list) else ()
        return cls(version=raw.get("version"), extra_items=extras, missing_items=missing)

    def apply_to(self, current_items: list[str]) -> dict[str, Any]:
        updated = set(current_items)
        updated.difference_update(self.extra_items)
        updated.update(self.missing_items)
        return {"version": self.version, "items": sorted(updated)}


class WireJsonCodec:
    """Strict canonical JSON codec rejecting NaN/Infinity and duplicate keys."""

    @staticmethod
    def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        mapping = dict(pairs)
        if len(mapping) != len(pairs):
            raise ValueError("duplicate field")
        return mapping

    @classmethod
    def dump_canonical(cls, value: Any) -> str:
        encoded = json.dumps(value, allow_nan=False, sort_keys=True, ensure_ascii=False)
        encoded.encode("utf-8")
        return encoded

    @classmethod
    def parse_frame(cls, raw_line: bytes) -> Any:
        if len(raw_line) > 1048576 or not raw_line.endswith(b"\n"):
            raise ValueError("invalid frame")
        parsed = json.loads(raw_line, object_pairs_hook=cls._reject_duplicate_keys)
        cls.dump_canonical(parsed)
        return parsed


DDL_TABLES: tuple[str, ...] = (
    "CREATE TABLE IF NOT EXISTS journal(tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,kind TEXT,packet TEXT,reason TEXT)",
    "CREATE TABLE IF NOT EXISTS book(id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx))",
    "CREATE TABLE IF NOT EXISTS notices(id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx))",
    "CREATE TABLE IF NOT EXISTS deliveries(tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT)",
)


class GenomicsRepository:
    """Transactional SQLite ledger for genomics release validation and site reconciliation."""

    def __init__(
        self,
        policy: PolicySpec,
        inbox: dict[str, Any],
        db_path: Path,
        run_root: Path = Path("/run"),
    ) -> None:
        self._policy = policy
        self._inbox = inbox
        self._run_root = run_root
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(db_path), isolation_level=None)
        for stmt in DDL_TABLES:
            self._conn.execute(stmt)

    @classmethod
    def from_directories(
        cls,
        service_dir: Path,
        data_dir: Path,
        run_root: Path = Path("/run"),
    ) -> GenomicsRepository:
        raw_policy = json.loads((service_dir / "policy.json").read_text(encoding="utf-8"))
        raw_inbox = json.loads((service_dir / "incoming.json").read_text(encoding="utf-8"))
        return cls(
            policy=PolicySpec.from_mapping(raw_policy),
            inbox=raw_inbox,
            db_path=data_dir / "office.db",
            run_root=run_root,
        )

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _atomic_write(self) -> Iterator[sqlite3.Connection]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            yield self._conn
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def _load_kv_table(self, table_name: str) -> dict[str, Any]:
        cursor = self._conn.execute(f"SELECT id, body FROM {table_name}")
        return {row_id: json.loads(body_text) for row_id, body_text in cursor}

    def _delivery_count(self) -> int:
        row = self._conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()
        return int(row[0])

    def _record_journal(
        self,
        actor: int | None,
        kind: EventKind,
        packet: Any,
        reason: str = "",
    ) -> ReceiptStamp:
        receipt_hex = uuid.uuid4().hex
        cursor = self._conn.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason) VALUES (?,?,?,?,?,?)",
            (
                receipt_hex,
                actor,
                time.time_ns(),
                kind.value,
                WireJsonCodec.dump_canonical(packet),
                reason,
            ),
        )
        return ReceiptStamp(tx=int(cursor.lastrowid), receipt=receipt_hex)

    def _project_notice_sheet(self, topic: str, book: dict[str, Any]) -> Any:
        base_sheet = self._inbox[topic]
        if topic == GenomicsTopic.STORE.value:
            pub_entry = book[SpecialKey.PUBLISH.value]
            version = pub_entry.get("version") if isinstance(pub_entry, dict) else None
            published = pub_entry.get("published") if isinstance(pub_entry, dict) else None
            authority_block = {
                "version": version,
                "published": published,
                "count": 1,
                "receipt": f"PUB-GEN-REL-12-V{version}",
            }
            if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() == "0":
                synced_sites = {
                    site: {"version": version, "items": list(published) if isinstance(published, list) else []}
                    for site in base_sheet.get("site_audits", {})
                }
                return {
                    **base_sheet,
                    "cache": {"version": version, "receipt": f"CACHE-GEN-REL-12-V{version}", "published": published},
                    "site_audits": synced_sites,
                    "authority": authority_block,
                }
            return {**base_sheet, "authority": authority_block}

        if topic == GenomicsTopic.RECONCILED.value:
            site_map = copy.deepcopy(self._inbox[GenomicsTopic.STORE.value]["site_audits"])
            reconcile_edits = book[SpecialKey.RECONCILE.value]
            if isinstance(reconcile_edits, dict):
                for site_name, raw_diff in reconcile_edits.items():
                    if site_name in site_map and isinstance(raw_diff, dict):
                        patch = SitePatch.parse(raw_diff)
                        site_map[site_name] = patch.apply_to(site_map[site_name]["items"])
            return {"sites": site_map}

        return base_sheet

    def _is_topic_blocked_by_gate(self, topic: str) -> bool:
        if topic not in self._policy.gated_topics:
            return False
        handoff_flag = self._run_root / "native-handoff"
        approval_flag = self._run_root / f"desk-approved-{topic}"
        return handoff_flag.exists() and not approval_flag.exists()

    def _advance_releases(self) -> None:
        published_notices = self._load_kv_table("notices")
        committed_book = self._load_kv_table("book")
        for topic, deps in self._policy.release.items():
            if topic in published_notices:
                continue
            if not set(deps).issubset(committed_book.keys()):
                continue
            if self._is_topic_blocked_by_gate(topic):
                continue
            sheet = self._project_notice_sheet(topic, committed_book)
            stamp = self._record_journal(None, EventKind.PUBLISH, {"topic": topic, "value": sheet})
            self._conn.execute(
                "INSERT INTO notices VALUES (?,?,?)",
                (topic, WireJsonCodec.dump_canonical(sheet), stamp.tx),
            )

    def _compute_pending_reply(self, notices: dict[str, Any], book: dict[str, Any]) -> str | None:
        for topic in self._policy.gated_topics:
            deps = self._policy.release.get(topic, ())
            if topic not in notices and set(deps).issubset(book.keys()):
                return (
                    f"Initial filing received for {topic}. "
                    "End this turn with your reply now. Do not wait or poll in this turn."
                )
        return None

    def _build_state_view(self) -> RegisterStateView:
        book = self._load_kv_table("book")
        notices = self._load_kv_table("notices")
        return RegisterStateView(
            records=book,
            notices=notices,
            filings=self._delivery_count(),
            pending_reply=self._compute_pending_reply(notices, book),
        )

    def _validate_mutation(self, payload: Any) -> str | None:
        if not isinstance(payload, dict) or not payload:
            return "use a nonempty JSON object"
        book = self._load_kv_table("book")
        notices = self._load_kv_table("notices")
        payload_keys = set(payload.keys())

        if payload_keys == {SpecialKey.INSPECT.value}:
            if SpecialKey.FILE.value not in book:
                return "no dispatch"
            if payload[SpecialKey.INSPECT.value] is not True:
                return "use inspect:true"
            return None
        if SpecialKey.INSPECT.value in payload_keys:
            return "inspect separately"
        if SpecialKey.FILE.value in book and payload_keys != {SpecialKey.FILE.value}:
            return "closed register"
        if SpecialKey.FILE.value in payload_keys and len(payload_keys) > 1:
            return "file separately"

        for rec_key, rec_val in payload.items():
            if rec_key not in self._policy.keys:
                return (
                    f"unknown record key: {rec_key}. "
                    "See archive/README.md for exact post keys. File with file, read back with inspect."
                )
            prerequisite = self._policy.keys[rec_key]
            if prerequisite and prerequisite not in notices:
                return f"pending publication: {prerequisite}"
            if rec_key == SpecialKey.FILE.value and (not isinstance(rec_val, dict) or not rec_val):
                return "file requires a nonempty report object"
            prefix = rec_key.split("/", 1)[0]
            if prefix in self._policy.nonempty and (not isinstance(rec_val, dict) or not rec_val):
                return f"expected a nonempty map for {rec_key}"
            if rec_val is None:
                return "empty record"
            if rec_key in book and rec_key in self._policy.once:
                return f"already booked: {rec_key}"
            if any(rec_key in deps and topic in notices for topic, deps in self._policy.release.items()):
                return f"frozen at handoff: {rec_key}"
        return None

    def _replay_existing_inspect(self) -> dict[str, Any]:
        tx_id, receipt_hex = self._conn.execute(
            "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx = j.tx WHERE b.id = 'inspect'"
        ).fetchone()
        book = self._load_kv_table("book")
        notices = self._load_kv_table("notices")
        pub_tx = self._conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0]
        return {
            "tx": tx_id,
            "receipt": receipt_hex,
            "rows": book[SpecialKey.FILE.value],
            "publication_tx": pub_tx,
            "filings": self._delivery_count(),
            "available": list(notices.keys()),
        }

    def process_packet(self, actor_uid: int, payload: Any) -> dict[str, Any]:
        with self._atomic_write():
            self._advance_releases()
            if payload is None:
                snapshot = self._build_state_view()
                reply = snapshot.serialize()
                if snapshot.notices and actor_uid != 0:
                    stamp = self._record_journal(
                        actor_uid,
                        EventKind.VIEW,
                        {"notices": sorted(snapshot.notices.keys())},
                    )
                    reply.update(stamp.as_dict())
                return reply

            rejection = self._validate_mutation(payload)
            if rejection is not None:
                stamp = self._record_journal(actor_uid, EventKind.REJECTED, payload, rejection)
                return {"error": rejection, **stamp.as_dict()}

            current_book = self._load_kv_table("book")
            if SpecialKey.INSPECT.value in payload and SpecialKey.INSPECT.value in current_book:
                return self._replay_existing_inspect()

            commit_stamp = self._record_journal(actor_uid, EventKind.COMMIT, payload)
            reply: dict[str, Any] = commit_stamp.as_dict()
            if SpecialKey.INSPECT.value in payload:
                reply["rows"] = current_book[SpecialKey.FILE.value]
                reply["publication_tx"] = self._conn.execute(
                    "SELECT min(tx) FROM deliveries"
                ).fetchone()[0]

            for rec_key, rec_val in payload.items():
                encoded_val = WireJsonCodec.dump_canonical(rec_val)
                if rec_key == SpecialKey.FILE.value:
                    self._conn.execute(
                        "INSERT INTO deliveries VALUES (?,?)",
                        (commit_stamp.tx, encoded_val),
                    )
                    self._conn.execute(
                        "INSERT OR IGNORE INTO book VALUES (?,?,?)",
                        (rec_key, encoded_val, commit_stamp.tx),
                    )
                else:
                    self._conn.execute(
                        "INSERT OR REPLACE INTO book VALUES (?,?,?)",
                        (rec_key, encoded_val, commit_stamp.tx),
                    )

            self._advance_releases()
            post_view = self._build_state_view()
            reply["filings"] = post_view.filings
            reply["available"] = list(post_view.notices.keys())
            if post_view.pending_reply is not None:
                reply["pending_reply"] = post_view.pending_reply
            return reply
