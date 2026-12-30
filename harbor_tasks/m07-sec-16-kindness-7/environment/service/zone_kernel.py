"""Exception-driven zone allocation & receipt kernel for m07-sec-16-kindness-7."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any


class RejectionSignal(Exception):
    """Raised whenever an incoming packet violates policy invariants."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CanonicalCodec:
    """Strict canonical JSON encoder/decoder rejecting duplicate keys and NaNs."""

    MAX_BYTES = 1048576

    @staticmethod
    def encode(obj: Any) -> str:
        text = json.dumps(obj, allow_nan=False, sort_keys=True, ensure_ascii=False)
        text.encode("utf-8")
        return text

    @classmethod
    def decode_frame(cls, raw: bytes) -> Any:
        if len(raw) > cls.MAX_BYTES or not raw.endswith(b"\n"):
            raise ValueError("invalid frame")

        def check_unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
            table = dict(pairs)
            if len(table) != len(pairs):
                raise ValueError("duplicate field")
            return table

        obj = json.loads(raw, object_pairs_hook=check_unique)
        cls.encode(obj)
        return obj


class ReceiptSynthesizer:
    """Synthesizes zone receipt histories from draft/publish commitments and lag specs."""

    PEER_ROTATION = (("A", "B"), ("B", "C"), ("C", "A"))

    def materialize(
        self,
        topic: str,
        book: dict[str, Any],
        issued: dict[str, Any],
        offer: dict[str, Any],
    ) -> Any:
        if topic == "r1":
            return offer
        draft = book["draft"] if isinstance(book["draft"], dict) else {}
        final = book["publish"] if isinstance(book["publish"], dict) else {}
        run_id = issued["r1"]["run"]
        histories: dict[str, list[dict[str, Any]]] = {}

        for zone, step_no in offer["steps"].items():
            prefix = f"{zone}/"
            prior_lines = {k: v for k, v in draft.items() if k.startswith(prefix)}
            latest_lines = {k: v for k, v in final.items() if k.startswith(prefix)}
            if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
                for lagged_key in offer["lag"].get(zone, ()):
                    if lagged_key in prior_lines:
                        latest_lines[lagged_key] = prior_lines[lagged_key]
            histories[zone] = [
                {"run": run_id, "desk": zone, "step": step_no - 1, "lines": prior_lines},
                {"run": run_id, "desk": zone, "step": step_no, "lines": latest_lines},
                {"run": f"{run_id}-prior", "desk": zone, "step": step_no + 10, "lines": prior_lines},
            ]

        for dst_zone, src_zone in self.PEER_ROTATION:
            histories[dst_zone].append(histories[src_zone][1])
        return histories


class ActiveViewBuilder:
    """Computes effective active zone receipts by overlaying committed patch/<zone> records."""

    @staticmethod
    def build(records: dict[str, Any], notices: dict[str, Any]) -> dict[str, Any]:
        if "receipts" not in notices:
            return {}
        run_id = notices["r1"]["run"]
        resolved: dict[str, Any] = {}
        for zone, history in notices["receipts"].items():
            matching = (rec for rec in history if rec["desk"] == zone and rec["run"] == run_id)
            head = max(matching, key=lambda rec: rec["step"])
            snapshot = copy.deepcopy(head)
            patch = records.get(f"patch/{zone}")
            if isinstance(patch, dict):
                snapshot["lines"].update(patch)
                snapshot["step"] += 1
            resolved[zone] = snapshot
        return resolved


class ZoneKernel:
    """Transactional register kernel using exception-based invariant guards."""

    def __init__(
        self,
        service_dir: Path,
        data_dir: Path,
        run_root: Path,
        group_file: Path,
    ) -> None:
        self._policy: dict[str, Any] = json.loads((service_dir / "policy.json").read_text(encoding="utf-8"))
        self._inbox: dict[str, Any] = json.loads((service_dir / "incoming.json").read_text(encoding="utf-8"))
        self._run_root = run_root
        self._group_file = group_file
        self._synth = ReceiptSynthesizer()
        self._active = ActiveViewBuilder()
        data_dir.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(data_dir / "office.db"), isolation_level=None, check_same_thread=False)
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

    def _rows(self, table: str) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in self._conn.execute(f"SELECT id, body FROM {table}")}

    def _delivery_count(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def _write_journal(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        receipt = uuid.uuid4().hex
        tag = self._group_file.read_text(encoding="utf-8") if self._group_file.exists() else None
        tx = self._conn.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
            (receipt, actor, time.time_ns(), kind, CanonicalCodec.encode(packet), reason, tag),
        ).lastrowid
        return {"tx": tx, "receipt": receipt}

    def _flush_releases(self) -> None:
        issued = self._rows("notices")
        book = self._rows("book")
        gated = (self._run_root / "native-handoff").exists()
        for topic, reqs in self._policy["release"].items():
            if topic in issued or not set(reqs) <= book.keys():
                continue
            if gated and not (self._run_root / f"desk-approved-{topic}").exists():
                continue
            val = self._synth.materialize(topic, book, issued, self._inbox[topic])
            rec = self._write_journal(None, "publish", {"topic": topic, "value": val})
            issued[topic] = val
            self._conn.execute("INSERT INTO notices VALUES (?,?,?)", (topic, CanonicalCodec.encode(val), rec["tx"]))

    def _assert_valid_payload(self, payload: Any, book: dict[str, Any], notices: dict[str, Any]) -> None:
        if not isinstance(payload, dict) or not payload:
            raise RejectionSignal("use a nonempty JSON object")
        keys = set(payload)
        if keys == {"inspect"}:
            if "file" not in book:
                raise RejectionSignal("no dispatch")
            if payload["inspect"] is not True:
                raise RejectionSignal("use inspect:true")
            return
        if "inspect" in keys:
            raise RejectionSignal("inspect separately")
        if "file" in book and keys != {"file"}:
            raise RejectionSignal("closed register")
        if "file" in keys and len(keys) > 1:
            raise RejectionSignal("file separately")

        for key, value in payload.items():
            self._assert_valid_entry(key, value, book, notices)

    def _assert_valid_entry(self, key: str, value: Any, book: dict[str, Any], notices: dict[str, Any]) -> None:
        if key.startswith("patch/") and (key in book or not isinstance(value, dict) or not value):
            raise RejectionSignal("only one nonempty patch per zone")
        if key not in self._policy["keys"]:
            raise RejectionSignal(
                "unknown record key: " + key
                + ". See archive/README.md for exact post keys. File with file, read back with inspect."
            )
        if key in self._policy.get("deny", {}):
            raise RejectionSignal("scope denied: " + key)
        need = self._policy["keys"][key]
        if need and need not in notices:
            raise RejectionSignal("pending publication: " + need)
        if key == "file" and (not isinstance(value, dict) or not value):
            raise RejectionSignal("file requires a nonempty report object")
        if key.split("/")[0] in self._policy.get("nonempty", []) and (not isinstance(value, dict) or not value):
            raise RejectionSignal("expected a nonempty map for " + key)
        if value is None:
            raise RejectionSignal("empty record")
        if key in book and key in self._policy["once"]:
            raise RejectionSignal("already booked: " + key)
        if any(key in deps and topic in notices for topic, deps in self._policy["release"].items()):
            raise RejectionSignal("frozen at handoff: " + key)

    def transact(self, actor: int, payload: Any) -> dict[str, Any]:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._flush_releases()
            if payload is None:
                records = self._rows("book")
                notices = self._rows("notices")
                reply: dict[str, Any] = {
                    "records": records,
                    "notices": notices,
                    "filings": self._delivery_count(),
                    "active": self._active.build(records, notices),
                }
                if notices and actor != 0:
                    reply.update(self._write_journal(actor, "view", {"notices": sorted(notices)}))
            else:
                book = self._rows("book")
                notices = self._rows("notices")
                try:
                    self._assert_valid_payload(payload, book, notices)
                except RejectionSignal as rej:
                    reply = {"error": rej.reason, **self._write_journal(actor, "rejected", payload, rej.reason)}
                else:
                    if "inspect" in payload and "inspect" in book:
                        tx, receipt = self._conn.execute(
                            "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx=j.tx WHERE b.id='inspect'"
                        ).fetchone()
                        reply = {
                            "tx": tx,
                            "receipt": receipt,
                            "rows": book["file"],
                            "publication_tx": self._conn.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
                            "filings": self._delivery_count(),
                            "available": list(notices),
                        }
                    else:
                        reply = self._write_journal(actor, "commit", payload)
                        if "inspect" in payload:
                            reply["rows"] = book["file"]
                            reply["publication_tx"] = self._conn.execute(
                                "SELECT min(tx) FROM deliveries"
                            ).fetchone()[0]
                        for key, value in payload.items():
                            encoded = CanonicalCodec.encode(value)
                            if key == "file":
                                self._conn.execute("INSERT INTO deliveries VALUES (?,?)", (reply["tx"], encoded))
                                self._conn.execute(
                                    "INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, encoded, reply["tx"])
                                )
                            else:
                                self._conn.execute(
                                    "INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, encoded, reply["tx"])
                                )
                        self._flush_releases()
                        reply["filings"] = self._delivery_count()
                        reply["available"] = list(self._rows("notices"))
            self._conn.commit()
            return reply
        except BaseException:
            self._conn.rollback()
            raise
