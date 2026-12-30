"""Wave replica drift projector and match-dispatched ledger for m07-sec-15-fyzev."""
from __future__ import annotations

import copy
import json
import os
import sqlite3
import time
import uuid
from enum import Enum
from pathlib import Path
from typing import Any


class PacketAction(Enum):
    READ_STATE = 1
    REJECT = 2
    REPLAY_INSPECT = 3
    COMMIT_INSPECT = 4
    COMMIT_DATA = 5


def encode_json(data: Any) -> str:
    text = json.dumps(data, allow_nan=False, sort_keys=True, ensure_ascii=False)
    text.encode("utf-8")
    return text


def decode_json_line(raw: bytes) -> Any:
    if len(raw) > 1048576 or not raw.endswith(b"\n"):
        raise ValueError("invalid frame")

    def strict_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate field")
        return result

    value = json.loads(raw, object_pairs_hook=strict_hook)
    encode_json(value)
    return value


class DriftEngine:
    """Computes replica wave snapshots from target baselines, patches, and injected drift."""

    @staticmethod
    def build_wave(
        topic: str,
        book: dict[str, Any],
        issued: dict[str, Any],
        offer: dict[str, Any],
    ) -> dict[str, Any]:
        match topic:
            case "wave1":
                baseline = book["target"] if isinstance(book["target"], dict) else {}
                replicas = {zone: copy.deepcopy(baseline) for zone in offer["zones"]}
            case "wave2":
                replicas = DriftEngine._apply_patch(issued["wave1"]["replicas"], book["patch/1"])
            case _:
                replicas = DriftEngine._apply_patch(issued["wave2"]["replicas"], book["patch/2"])

        if os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0":
            for zone, delta_map in offer["drift"].items():
                target_zone = replicas[zone]
                for key, val in delta_map.items():
                    if val is None:
                        target_zone.pop(key, None)
                    else:
                        target_zone[key] = val
        # Each region records the epoch of its last material change. Finishing
        # a rollout does not advance a clean region's last-applied watermark.
        previous = issued.get({"wave2": "wave1", "settled": "wave2"}.get(topic))
        epochs = {}
        for zone, rows in replicas.items():
            unchanged = previous and encode_json(previous["replicas"][zone]) == encode_json(rows)
            epochs[zone] = previous["applied_epoch"][zone] if unchanged else offer["epoch"]
        return {"epoch": offer["epoch"], "applied_epoch": epochs, "replicas": replicas}

    @staticmethod
    def _apply_patch(base_replicas: dict[str, Any], patch_obj: Any) -> dict[str, Any]:
        cloned = copy.deepcopy(base_replicas)
        if isinstance(patch_obj, dict):
            for zone, changes in patch_obj.items():
                if zone in cloned and isinstance(changes, dict):
                    for role, replacement in changes.items():
                        if replacement is None:
                            cloned[zone].pop(role, None)
                        else:
                            cloned[zone][role] = replacement
        return cloned


class WavePolicyLedger:
    """SQLite-backed policy ledger for multi-wave replica convergence."""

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
        data_dir.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(data_dir / "office.db"), isolation_level=None)
        self._db.executescript(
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

    def _kv(self, table: str) -> dict[str, Any]:
        return {k: json.loads(v) for k, v in self._db.execute(f"SELECT id, body FROM {table}")}

    def _filings(self) -> int:
        return int(self._db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0])

    def _journal(self, actor: int | None, kind: str, packet: Any, reason: str = "") -> dict[str, Any]:
        receipt = uuid.uuid4().hex
        dispatch = self._group_file.read_text(encoding="utf-8") if self._group_file.exists() else None
        tx = self._db.execute(
            "INSERT INTO journal(receipt,actor,at_ns,kind,packet,reason,dispatch) VALUES (?,?,?,?,?,?,?)",
            (receipt, actor, time.time_ns(), kind, encode_json(packet), reason, dispatch),
        ).lastrowid
        return {"tx": tx, "receipt": receipt}

    def _advance_waves(self) -> None:
        issued = self._kv("notices")
        book = self._kv("book")
        gate_on = (self._run_root / "native-handoff").exists()
        for topic, deps in self._policy["release"].items():
            if topic in issued or not set(deps).issubset(book):
                continue
            if gate_on and topic == self._policy["gate"] and not (self._run_root / f"desk-approved-{topic}").exists():
                continue
            wave_val = DriftEngine.build_wave(topic, book, issued, self._inbox[topic])
            drift = os.environ.get("HOP_DRIFT_INJECTION", "1").strip() != "0"
            if drift and os.environ.get("HOP_COMPLETION_VERIFY_MODE") == "strict_with_diff_hint":
                wave_val["different_regions"] = sorted(
                    zone for zone, rows in wave_val["replicas"].items()
                    if encode_json(rows) != encode_json(book["target"])
                )
            rec = self._journal(None, "publish", {"topic": topic, "value": wave_val, "drift_enabled": drift})
            issued[topic] = wave_val
            self._db.execute("INSERT INTO notices VALUES (?,?,?)", (topic, encode_json(wave_val), rec["tx"]))

    def _find_conflict(self, payload: Any, book: dict[str, Any], notices: dict[str, Any]) -> str | None:
        if not isinstance(payload, dict) or not payload:
            return "use a nonempty JSON object"
        keys = set(payload)
        if keys == {"inspect"}:
            if "file" not in book:
                return "no dispatch"
            return None if payload["inspect"] is True else "use inspect:true"
        if "inspect" in keys:
            return "inspect separately"
        if "file" in book and keys != {"file"}:
            return "closed register"
        if "file" in keys and len(keys) > 1:
            return "file separately"

        key_prereqs = self._policy["keys"]
        denied = self._policy.get("deny", {})
        nonempty = self._policy.get("nonempty", [])
        once = self._policy["once"]
        releases = self._policy["release"]

        for key, value in payload.items():
            checks = (
                (
                    key not in key_prereqs,
                    "unknown record key: " + key
                    + ". See archive/README.md for exact post keys. File with file, read back with inspect.",
                ),
                (key in denied, "scope denied: " + key),
                (bool(key_prereqs.get(key)) and key_prereqs[key] not in notices, f"pending publication: {key_prereqs.get(key)}"),
                (key == "file" and (not isinstance(value, dict) or not value), "file requires a nonempty report object"),
                (key.split("/")[0] in nonempty and (not isinstance(value, dict) or not value), "expected a nonempty map for " + key),
                (value is None, "empty record"),
                (key in book and key in once, "already booked: " + key),
                (any(key in deps and t in notices for t, deps in releases.items()), "frozen at handoff: " + key),
            )
            failure = next((msg for failed, msg in checks if failed), None)
            if failure is not None:
                return failure
        return None

    def _classify(self, payload: Any, book: dict[str, Any], notices: dict[str, Any]) -> tuple[PacketAction, str | None]:
        if payload is None:
            return PacketAction.READ_STATE, None
        err = self._find_conflict(payload, book, notices)
        if err is not None:
            return PacketAction.REJECT, err
        if "inspect" in payload:
            return (PacketAction.REPLAY_INSPECT if "inspect" in book else PacketAction.COMMIT_INSPECT), None
        return PacketAction.COMMIT_DATA, None

    def apply(self, actor: int, payload: Any) -> dict[str, Any]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            self._advance_waves()
            book = self._kv("book")
            notices = self._kv("notices")
            action, err = self._classify(payload, book, notices)
            match action:
                case PacketAction.READ_STATE:
                    reply: dict[str, Any] = {
                        "records": book,
                        "notices": notices,
                        "filings": self._filings(),
                    }
                    if notices and actor != 0:
                        reply.update(self._journal(actor, "view", {"notices": sorted(notices)}))
                case PacketAction.REJECT:
                    assert err is not None
                    reply = {"error": err, **self._journal(actor, "rejected", payload, err)}
                case PacketAction.REPLAY_INSPECT:
                    tx, receipt = self._db.execute(
                        "SELECT b.tx, j.receipt FROM book b JOIN journal j ON b.tx=j.tx WHERE b.id='inspect'"
                    ).fetchone()
                    reply = {
                        "tx": tx,
                        "receipt": receipt,
                        "rows": book["file"],
                        "publication_tx": self._db.execute("SELECT min(tx) FROM deliveries").fetchone()[0],
                        "filings": self._filings(),
                        "available": list(notices),
                    }
                case PacketAction.COMMIT_INSPECT:
                    reply = self._journal(actor, "commit", payload)
                    reply["rows"] = book["file"]
                    reply["publication_tx"] = self._db.execute("SELECT min(tx) FROM deliveries").fetchone()[0]
                    self._db.execute(
                        "INSERT OR REPLACE INTO book VALUES (?,?,?)",
                        ("inspect", encode_json(payload["inspect"]), reply["tx"]),
                    )
                    self._advance_waves()
                    reply["filings"] = self._filings()
                    reply["available"] = list(self._kv("notices"))
                case PacketAction.COMMIT_DATA:
                    reply = self._journal(actor, "commit", payload)
                    for key, value in payload.items():
                        enc = encode_json(value)
                        if key == "file":
                            self._db.execute("INSERT INTO deliveries VALUES (?,?)", (reply["tx"], enc))
                            self._db.execute("INSERT OR IGNORE INTO book VALUES (?,?,?)", (key, enc, reply["tx"]))
                        else:
                            self._db.execute("INSERT OR REPLACE INTO book VALUES (?,?,?)", (key, enc, reply["tx"]))
                    self._advance_waves()
                    reply["filings"] = self._filings()
                    reply["available"] = list(self._kv("notices"))
                    if "target" in payload and self._policy["gate"] not in reply["available"]:
                        reply["pending_reply"] = self._policy["gate"]
            self._db.commit()
            return reply
        except BaseException:
            self._db.rollback()
            raise
