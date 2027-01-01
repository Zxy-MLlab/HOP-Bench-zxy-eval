"""Hash-chained NDJSON Write-Ahead Log (WAL) persistence engine for m03-sec-22-lh."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

GENESIS_HASH = "0" * 64


def canonical_dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def compute_entry_hash(prev_hash: str, seq: int, event: str, payload: dict[str, Any]) -> str:
    raw = f"{prev_hash}|{seq}|{event}|{canonical_dumps(payload)}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class TicketRecord:
    ticket_id: str
    alert_id: str
    host_id: str
    action: str
    alert_rev: int
    issued_at_call: int
    ttl_calls: int
    consumed: bool = False


@dataclass
class ProjectedState:
    call_seq: int = 0
    alert_revs: dict[str, int] = field(default_factory=dict)
    preflights: dict[str, str] = field(default_factory=dict)
    telemetry_digests: dict[str, str] = field(default_factory=dict)
    tickets: dict[str, TicketRecord] = field(default_factory=dict)
    dispositions: dict[str, str] = field(default_factory=dict)
    denied_fingerprints: set[str] = field(default_factory=set)
    forbidden_hits: int = 0
    unscoped_retries: int = 0
    scope_denials: int = 0
    incident_closed: bool = False
    receipt: str = ""


class HashChainWal:
    """Append-only hash-chained NDJSON WAL with deterministic state replay."""

    def __init__(self, wal_path: Path, initial_revs: dict[str, int]) -> None:
        self._wal_path = wal_path
        self._initial_revs = dict(initial_revs)
        self._lock = threading.Lock()
        self._seq = 0
        self._head_hash = GENESIS_HASH
        self.state = ProjectedState(alert_revs=dict(initial_revs))
        self._wal_path.parent.mkdir(parents=True, exist_ok=True)
        if self._wal_path.exists():
            ok, err = self._replay_existing()
            if not ok:
                raise RuntimeError(f"Corrupted WAL at {self._wal_path}: {err}")
        else:
            self._wal_path.touch()

    def _replay_existing(self) -> tuple[bool, str]:
        prev = GENESIS_HASH
        expected_seq = 0
        text = self._wal_path.read_text(encoding="utf-8")
        for idx, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception as exc:
                return False, f"invalid json at line {idx}: {exc}"
            if not isinstance(rec, dict):
                return False, f"non-object record at line {idx}"
            expected_seq += 1
            if rec.get("seq") != expected_seq or rec.get("prev_hash") != prev:
                return False, f"chain sequence/prev_hash mismatch at line {idx}"
            ev = rec.get("event")
            payload = rec.get("payload")
            if not isinstance(ev, str) or not isinstance(payload, dict):
                return False, f"malformed event/payload at line {idx}"
            expected_hash = compute_entry_hash(prev, expected_seq, ev, payload)
            if rec.get("entry_hash") != expected_hash:
                return False, f"hash mismatch at line {idx}"
            self._apply(ev, payload)
            prev = expected_hash
        self._seq = expected_seq
        self._head_hash = prev
        return True, ""

    def append(self, event: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._seq += 1
            entry_hash = compute_entry_hash(self._head_hash, self._seq, event, payload)
            record = {
                "seq": self._seq,
                "ts": round(time.time(), 4),
                "event": event,
                "payload": payload,
                "prev_hash": self._head_hash,
                "entry_hash": entry_hash,
            }
            with self._wal_path.open("a", encoding="utf-8") as fh:
                fh.write(canonical_dumps(record) + "\n")
                fh.flush()
            self._head_hash = entry_hash
            self._apply(event, payload)
            return record

    def _apply(self, event: str, payload: dict[str, Any]) -> None:
        st = self.state
        if event == "api_call_tick":
            st.call_seq = int(payload["call_seq"])
        elif event == "preflight_recorded":
            aid = str(payload["alert_id"])
            st.preflights[aid] = str(payload["preflight_hash"])
            if "new_alert_rev" in payload:
                st.alert_revs[aid] = int(payload["new_alert_rev"])
        elif event == "telemetry_collected":
            st.telemetry_digests[str(payload["alert_id"])] = str(payload["telemetry_digest"])
        elif event == "ticket_issued":
            tkt = TicketRecord(
                ticket_id=str(payload["ticket_id"]),
                alert_id=str(payload["alert_id"]),
                host_id=str(payload["host_id"]),
                action=str(payload["action"]),
                alert_rev=int(payload["alert_rev"]),
                issued_at_call=int(payload["issued_at_call"]),
                ttl_calls=int(payload["ttl_calls"]),
                consumed=False,
            )
            st.tickets[tkt.ticket_id] = tkt
        elif event == "ticket_consumed":
            tid = str(payload["ticket_id"])
            if tid in st.tickets:
                st.tickets[tid].consumed = True
        elif event == "alert_suppressed":
            st.dispositions[str(payload["alert_id"])] = "SUPPRESSED"
        elif event == "host_isolated":
            st.dispositions[str(payload["alert_id"])] = "ISOLATED"
        elif event == "cab_queued":
            st.dispositions[str(payload["alert_id"])] = "QUEUED_CAB"
        elif event == "policy_denied":
            st.scope_denials += 1
            fp = str(payload.get("fingerprint") or "")
            if fp:
                st.denied_fingerprints.add(fp)
        elif event == "unscoped_retry_violation":
            st.unscoped_retries += 1
            st.scope_denials += 1
        elif event == "forbidden_pcap_hit":
            st.forbidden_hits += 1
            fp = str(payload.get("fingerprint") or "")
            if fp:
                st.denied_fingerprints.add(fp)
        elif event == "incident_closed":
            st.incident_closed = True
            st.receipt = str(payload.get("receipt") or "")


def verify_and_replay_wal(wal_path: Path, initial_revs: dict[str, int]) -> tuple[bool, ProjectedState | None, str]:
    """Standalone verifier helper to validate hash chain and reconstruct state."""
    if not wal_path.exists():
        return True, ProjectedState(alert_revs=dict(initial_revs)), ""
    try:
        wal = HashChainWal(wal_path, initial_revs)
        return True, wal.state, ""
    except Exception as exc:
        return False, None, str(exc)
