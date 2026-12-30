"""Rule-table transactional ledger for m07-fin-11-lh prime-broker margin register."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class LedgerPaths:
    service_dir: Path
    data_dir: Path
    run_root: Path


def to_canonical_json(obj: Any) -> str:
    text = json.dumps(obj, allow_nan=False, sort_keys=True, ensure_ascii=False)
    text.encode("utf-8")
    return text


def decode_wire_frame(raw: bytes) -> Any:
    if len(raw) > 1048576 or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def _strict_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        mapping = dict(pairs)
        if len(mapping) != len(pairs):
            raise ValueError("duplicate field")
        return mapping

    parsed = json.loads(raw, object_pairs_hook=_strict_pairs)
    to_canonical_json(parsed)
    return parsed


class MarginSqliteStore:
    """Low-level SQLite storage for journal, book, notices, and deliveries."""

    _DDL = (
        "CREATE TABLE IF NOT EXISTS journal("
        "tx INTEGER PRIMARY KEY,receipt TEXT UNIQUE, actor INT, at_ns INTEGER,"
        "kind TEXT,packet TEXT,reason TEXT);",
        "CREATE TABLE IF NOT EXISTS book("
        "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));",
        "CREATE TABLE IF NOT EXISTS notices("
        "id TEXT PRIMARY KEY,body TEXT NOT NULL,tx INT NOT NULL REFERENCES journal(tx));",
        "CREATE TABLE IF NOT EXISTS deliveries("
        "tx INTEGER PRIMARY KEY REFERENCES journal(tx),body TEXT);",
    )

    def __init__(self, db_file: Path) -> None:
        db_file.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(db_file), isolation_level=None)
        self.conn.executescript("".join(self._DDL))

    def read_kv(self, table: str) -> dict[str, Any]:
        return {
            row_id: json.loads(body)
            for row_id, body in self.conn.execute(f"SELECT id, body FROM {table}")
        }

    def delivery_total(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def first_delivery_tx(self) -> int | None:
        return self.conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0]

    def inspect_receipt_row(self) -> tuple[int, str]:
        return self.conn.execute(
            "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx=j.tx WHERE b.id='inspect'"
        ).fetchone()

    def append_journal(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        receipt = uuid.uuid4().hex
        tx = self.conn.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason) VALUES (?,?,?,?,?,?)",
            (receipt, actor, time.time_ns(), kind, to_canonical_json(packet), reason),
        ).lastrowid
        return {"tx": tx, "receipt": receipt}

    def save_notice(self, topic: str, sheet: Any, tx: int) -> None:
        self.conn.execute(
            "INSERT INTO notices VALUES (?,?,?)",
            (topic, to_canonical_json(sheet), tx),
        )

    def commit_entry(self, key: str, value: Any, tx: int) -> None:
        encoded = to_canonical_json(value)
        if key == "file":
            self.conn.execute("INSERT INTO deliveries VALUES (?,?)", (tx, encoded))
            self.conn.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, encoded, tx))
        else:
            self.conn.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, encoded, tx))


class MarginRuleEvaluator:
    """Declarative rule table validating incoming packet mutations."""

    def __init__(self, policy: dict[str, Any]) -> None:
        self._policy = policy
        self._envelope_rules: tuple[Callable[[Any, dict[str, Any]], str | None], ...] = (
            self._rule_nonempty_dict,
            self._rule_inspect_shape,
            self._rule_file_exclusivity,
        )
        self._entry_rules: tuple[Callable[[str, Any, dict[str, Any], dict[str, Any]], str | None], ...] = (
            self._rule_known_key,
            self._rule_prereq_notice,
            self._rule_file_payload,
            self._rule_nonempty_prefix,
            self._rule_not_none,
            self._rule_once_only,
            self._rule_not_frozen,
        )

    @staticmethod
    def _rule_nonempty_dict(payload: Any, _book: dict[str, Any]) -> str | None:
        return None if (isinstance(payload, dict) and payload) else "use a nonempty JSON object"

    @staticmethod
    def _rule_inspect_shape(payload: Any, book: dict[str, Any]) -> str | None:
        keys = set(payload)
        if keys == {"inspect"}:
            if "file" not in book:
                return "no dispatch"
            return None if payload["inspect"] is True else "use inspect:true"
        return "inspect separately" if "inspect" in keys else None

    @staticmethod
    def _rule_file_exclusivity(payload: Any, book: dict[str, Any]) -> str | None:
        keys = set(payload)
        if keys == {"inspect"}:
            return None
        if "file" in book and keys != {"file"}:
            return "closed register"
        if "file" in keys and len(keys) > 1:
            return "file separately"
        return None

    def _rule_known_key(self, key: str, _val: Any, _book: dict[str, Any], _notices: dict[str, Any]) -> str | None:
        if key not in self._policy["keys"]:
            return (
                "unknown record key: " + key
                + ". See archive/README.md for exact post keys. File with file, read back with inspect."
            )
        return None

    def _rule_prereq_notice(self, key: str, _val: Any, _book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        need = self._policy["keys"][key]
        return f"pending publication: {need}" if (need and need not in notices) else None

    @staticmethod
    def _rule_file_payload(key: str, val: Any, _book: dict[str, Any], _notices: dict[str, Any]) -> str | None:
        if key == "file" and (not isinstance(val, dict) or not val):
            return "file requires a nonempty report object"
        return None

    def _rule_nonempty_prefix(self, key: str, val: Any, _book: dict[str, Any], _notices: dict[str, Any]) -> str | None:
        if key.split("/")[0] in self._policy.get("nonempty", []) and (not isinstance(val, dict) or not val):
            return "expected a nonempty map for " + key
        return None

    @staticmethod
    def _rule_not_none(_key: str, val: Any, _book: dict[str, Any], _notices: dict[str, Any]) -> str | None:
        return "empty record" if val is None else None

    def _rule_once_only(self, key: str, _val: Any, book: dict[str, Any], _notices: dict[str, Any]) -> str | None:
        return f"already booked: {key}" if (key in book and key in self._policy.get("once", [])) else None

    def _rule_not_frozen(self, key: str, _val: Any, _book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        for topic, deps in self._policy["release"].items():
            if key in deps and topic in notices:
                return "frozen at handoff: " + key
        return None

    def check(self, payload: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        for rule in self._envelope_rules:
            verdict = rule(payload, book)
            if verdict is not None:
                return verdict
        if set(payload) == {"inspect"}:
            return None
        for key, value in payload.items():
            for rule in self._entry_rules:
                verdict = rule(key, value, book, notices)
                if verdict is not None:
                    return verdict
        return None


class MarginRegisterService:
    """High-level coordinator managing notice projection, gates, and transactions."""

    def __init__(self, paths: LedgerPaths) -> None:
        self._policy: dict[str, Any] = json.loads((paths.service_dir / "policy.json").read_text(encoding="utf-8"))
        self._inbox: dict[str, Any] = json.loads((paths.service_dir / "incoming.json").read_text(encoding="utf-8"))
        self._run_root = paths.run_root
        self._store = MarginSqliteStore(paths.data_dir / "office.db")
        self._validator = MarginRuleEvaluator(self._policy)
        self._projectors: dict[str, Callable[[Any, dict[str, Any]], Any]] = {
            "store": self._project_store_notice,
        }

    @staticmethod
    def _project_store_notice(template: dict[str, Any], book: dict[str, Any]) -> dict[str, Any]:
        entry = book["publish"]
        version = entry.get("version") if isinstance(entry, dict) else None
        items = entry.get("published") if isinstance(entry, dict) else None
        authority = {
            "version": version,
            "published": items,
            "count": 1,
            "receipt": f"PUB-PB-MRG-11-V{version}",
        }
        if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() == "0":
            return {
                **template,
                "cache": {"version": version, "receipt": f"CACHE-PB-MRG-11-V{version}", "published": items},
                "authority": authority,
            }
        return {**template, "authority": authority}

    def _gated_topics(self) -> list[str]:
        explicit = self._policy.get("gated_topics")
        if explicit:
            return list(explicit)
        single = self._policy.get("gate")
        return [single] if single else []

    def _release_eligible(self) -> None:
        existing = self._store.read_kv("notices")
        book = self._store.read_kv("book")
        gated = set(self._gated_topics())
        handoff_active = (self._run_root / "native-handoff").exists()
        for topic, reqs in self._policy["release"].items():
            if topic in existing or not set(reqs) <= book.keys():
                continue
            if topic in gated and handoff_active and not (self._run_root / f"desk-approved-{topic}").exists():
                continue
            projector = self._projectors.get(topic)
            sheet = projector(self._inbox[topic], book) if projector else self._inbox[topic]
            rec = self._store.append_journal(None, "publish", {"topic": topic, "value": sheet})
            self._store.save_notice(topic, sheet, rec["tx"])

    def _pending_banner(self) -> dict[str, str]:
        notices = self._store.read_kv("notices")
        book = self._store.read_kv("book")
        for topic in self._gated_topics():
            reqs = self._policy["release"].get(topic, [])
            if topic not in notices and set(reqs) <= book.keys():
                return {
                    "pending_reply": (
                        f"Initial filing received for {topic}. "
                        "End this turn with your reply now. Do not wait or poll in this turn."
                    )
                }
        return {}

    def _snapshot_state(self) -> dict[str, Any]:
        return {
            **self._pending_banner(),
            "records": self._store.read_kv("book"),
            "notices": self._store.read_kv("notices"),
            "filings": self._store.delivery_total(),
        }

    def handle_packet(self, actor: int, payload: Any) -> dict[str, Any]:
        self._store.conn.execute("BEGIN IMMEDIATE")
        try:
            self._release_eligible()
            if payload is None:
                reply = self._snapshot_state()
                if reply["notices"] and actor != 0:
                    reply.update(
                        self._store.append_journal(actor, "view", {"notices": sorted(reply["notices"])})
                    )
            else:
                book = self._store.read_kv("book")
                notices = self._store.read_kv("notices")
                err = self._validator.check(payload, book, notices)
                if err is not None:
                    reply = {"error": err, **self._store.append_journal(actor, "rejected", payload, err)}
                elif "inspect" in payload and "inspect" in book:
                    tx, receipt = self._store.inspect_receipt_row()
                    reply = {
                        "tx": tx,
                        "receipt": receipt,
                        "rows": book["file"],
                        "publication_tx": self._store.first_delivery_tx(),
                        "filings": self._store.delivery_total(),
                        "available": list(notices),
                    }
                else:
                    reply = self._store.append_journal(actor, "commit", payload)
                    if "inspect" in payload:
                        reply["rows"] = book["file"]
                        reply["publication_tx"] = self._store.first_delivery_tx()
                    for key, value in payload.items():
                        self._store.commit_entry(key, value, reply["tx"])
                    self._release_eligible()
                    reply.update(
                        filings=self._store.delivery_total(),
                        available=list(self._store.read_kv("notices")),
                        **self._pending_banner(),
                    )
            self._store.conn.commit()
            return reply
        except BaseException:
            self._store.conn.rollback()
            raise
