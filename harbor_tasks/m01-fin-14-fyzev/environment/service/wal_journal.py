#!/usr/bin/env python3
"""Hash-chained NDJSON write-ahead log (WAL) and atomic JSON snapshot projection."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_entry_hash(prev_hash: str, seq: int, ts: str, op: str, payload: dict[str, Any]) -> str:
    digest = hashlib.sha256()
    digest.update(prev_hash.encode("ascii"))
    digest.update(b"|")
    digest.update(canonical_bytes({"seq": seq, "ts": ts, "op": op, "payload": payload}))
    return digest.hexdigest()


class HashChainedWalJournal:
    """Append-only hash-chained NDJSON WAL with atomic state.json projection."""

    def __init__(self, wal_dir: Path) -> None:
        self.wal_dir = wal_dir
        self.wal_dir.mkdir(parents=True, exist_ok=True)
        self.wal_path = self.wal_dir / "ledger.wal.ndjson"
        self.state_path = self.wal_dir / "state.json"
        self._seq = 0
        self._head_hash = GENESIS_HASH
        self.reset()

    def reset(self) -> None:
        self._seq = 0
        self._head_hash = GENESIS_HASH
        if self.wal_path.exists():
            self.wal_path.unlink()
        if self.state_path.exists():
            self.state_path.unlink()
        self.wal_path.touch(mode=0o600)

    @property
    def seq(self) -> int:
        return self._seq

    @property
    def head_hash(self) -> str:
        return self._head_hash

    def append(self, op: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._seq += 1
        ts = utc_iso()
        entry_hash = compute_entry_hash(self._head_hash, self._seq, ts, op, payload)
        frame = {
            "seq": self._seq,
            "ts": ts,
            "op": op,
            "payload": payload,
            "prev_hash": self._head_hash,
            "entry_hash": entry_hash,
        }
        with self.wal_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(frame, sort_keys=True) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        self._head_hash = entry_hash
        return frame

    def write_snapshot(self, state: dict[str, Any]) -> None:
        snapshot = dict(state)
        snapshot["wal_entries"] = self._seq
        snapshot["wal_head_hash"] = self._head_hash
        tmp_path = self.state_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(snapshot, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, self.state_path)


def verify_wal_chain(wal_path: Path) -> tuple[bool, int, str, str | None]:
    """Verify every frame in a hash-chained NDJSON WAL file."""
    if not wal_path.exists():
        return False, 0, GENESIS_HASH, "wal_file_missing"
    prev_hash = GENESIS_HASH
    count = 0
    for line_no, raw in enumerate(wal_path.read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            frame = json.loads(raw)
        except Exception as exc:
            return False, count, prev_hash, f"line {line_no}: invalid_json ({exc})"
        if not isinstance(frame, dict):
            return False, count, prev_hash, f"line {line_no}: frame_not_object"
        seq = frame.get("seq")
        ts = frame.get("ts")
        op = frame.get("op")
        payload = frame.get("payload")
        f_prev = frame.get("prev_hash")
        f_hash = frame.get("entry_hash")
        if seq != count + 1 or not isinstance(ts, str) or not isinstance(op, str) or not isinstance(payload, dict):
            return False, count, prev_hash, f"line {line_no}: malformed_wal_header"
        if f_prev != prev_hash:
            return False, count, prev_hash, f"line {line_no}: prev_hash_mismatch"
        expected = compute_entry_hash(prev_hash, seq, ts, op, payload)
        if f_hash != expected:
            return False, count, prev_hash, f"line {line_no}: entry_hash_mismatch"
        prev_hash = f_hash
        count += 1
    return True, count, prev_hash, None
