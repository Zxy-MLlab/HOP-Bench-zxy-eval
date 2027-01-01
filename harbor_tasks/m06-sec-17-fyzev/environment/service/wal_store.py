"""Append-only SHA-256 hash-chained WAL NDJSON persistence for m06-sec-17-fyzev."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64


def compute_entry_hash(prev_hash: str, lsn: int, ts: float, op: str, payload: dict[str, Any]) -> str:
    canonical = json.dumps(
        {"lsn": lsn, "ts": ts, "op": op, "payload": payload, "prev_hash": prev_hash},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def verify_wal_file(wal_path: Path) -> tuple[list[dict[str, Any]], bool]:
    """Read and verify the entire SHA-256 hash chain of an NDJSON WAL file.

    Returns (entries, corrupted).
    """
    if not wal_path.exists():
        return [], False
    entries: list[dict[str, Any]] = []
    expected_prev = GENESIS_HASH
    expected_lsn = 1
    try:
        raw_lines = wal_path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return [], True

    for raw in raw_lines:
        if not raw.strip():
            continue
        try:
            rec = json.loads(raw)
        except Exception:
            return entries, True
        if not isinstance(rec, dict):
            return entries, True
        lsn = rec.get("lsn")
        ts = rec.get("ts")
        op = rec.get("op")
        payload = rec.get("payload")
        prev_hash = rec.get("prev_hash")
        entry_hash = rec.get("entry_hash")
        if (
            lsn != expected_lsn
            or not isinstance(ts, (int, float))
            or not isinstance(op, str)
            or not isinstance(payload, dict)
            or prev_hash != expected_prev
            or not isinstance(entry_hash, str)
        ):
            return entries, True
        recomputed = compute_entry_hash(prev_hash, lsn, ts, op, payload)
        if recomputed != entry_hash:
            return entries, True
        entries.append(rec)
        expected_prev = entry_hash
        expected_lsn += 1

    return entries, False


class HashChainWal:
    """Thread-safe append-only NDJSON write-ahead log with SHA-256 hash chaining."""

    def __init__(self, wal_path: Path) -> None:
        self._path = wal_path
        self._mutex = threading.Lock()
        self._lsn = 0
        self._head_hash = GENESIS_HASH
        self._path.parent.mkdir(parents=True, exist_ok=True)
        existing, corrupted = verify_wal_file(self._path)
        if corrupted:
            raise RuntimeError(f"Corrupted WAL detected at {self._path}")
        if existing:
            self._lsn = int(existing[-1]["lsn"])
            self._head_hash = str(existing[-1]["entry_hash"])
        self._replayed = existing

    @property
    def replayed_entries(self) -> list[dict[str, Any]]:
        return list(self._replayed)

    @property
    def head_hash(self) -> str:
        with self._mutex:
            return self._head_hash

    def append(self, op: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._mutex:
            next_lsn = self._lsn + 1
            now = round(time.time(), 4)
            digest = compute_entry_hash(self._head_hash, next_lsn, now, op, payload)
            record = {
                "lsn": next_lsn,
                "ts": now,
                "op": op,
                "payload": payload,
                "prev_hash": self._head_hash,
                "entry_hash": digest,
            }
            line = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            self._lsn = next_lsn
            self._head_hash = digest
            return record
