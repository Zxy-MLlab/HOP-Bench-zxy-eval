"""Staged streaming generator pipeline and SQLite ledger gateway for margin buffers (m04-fin-13-realxuzijun)."""
from __future__ import annotations

import itertools
import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Generator, Iterable

import imb_seed


def stage_sequence_indices(limit: int = 264) -> Generator[int, None, None]:
    """Stage 1: yield 1-based monotonic tick sequence numbers."""
    yield from itertools.islice(itertools.count(1), limit)


def stage_hydrate_span_ticks(window: str, seq_stream: Iterable[int]) -> Generator[dict[str, Any], None, None]:
    """Stage 2: expand each sequence number into a SPAN intraday heartbeat dict."""
    for idx in seq_stream:
        yield {
            "signal": "INTRADAY_SPAN_HEARTBEAT",
            "window": window,
            "seq": idx,
            "account_ref": f"CLR-{801 + (idx % 8)}",
            "risk_node": f"CCP-SPAN-{(idx % 6) + 1}",
            "detail": (
                f"[{window} SPAN Tick #{idx:03d}] Intraday portfolio risk re-evaluation completed across "
                f"clearing partition #{(idx % 8) + 1}; collateral coverage ratio above warning band; "
                f"no initial-margin add-on, collateral top-up, or default liquidation triggered."
            ),
        }


def stage_inject_binding_call(
    window: str,
    heartbeat_stream: Iterable[dict[str, Any]],
) -> Generator[dict[str, Any], None, None]:
    """Stage 3: splice the window's binding call directive at its deterministic offset."""
    insert_at = 125 + imb_seed.WINDOWS.index(window) * 10
    directive = dict(imb_seed.WINDOW_DIRECTIVES[window])
    emitted = False
    for pos, frame in enumerate(heartbeat_stream):
        if pos == insert_at:
            yield directive
            emitted = True
        yield frame
    if not emitted:
        yield directive


def run_window_pipeline(window: str) -> list[dict[str, Any]]:
    """Compose all three generator stages into a materialized window stream."""
    s1 = stage_sequence_indices(264)
    s2 = stage_hydrate_span_ticks(window, s1)
    s3 = stage_inject_binding_call(window, s2)
    return list(s3)


class MarginLedgerGateway:
    """Thread-safe SQLite clearing ledger and append-only HTTP audit gateway."""

    def __init__(self, state_dir: Path, log_dir: Path) -> None:
        state_dir.mkdir(parents=True, exist_ok=True)
        log_dir.mkdir(parents=True, exist_ok=True)
        self._db = state_dir / "margin_ledger.db"
        self._audit = log_dir / "http_audit.jsonl"
        self._guard = threading.Lock()
        self._seq_no = 0
        self._staged_active: tuple[str, ...] = ()
        self._staged_shortfall: tuple[str, ...] = ()
        self._prepare_tables()

    def _prepare_tables(self) -> None:
        with sqlite3.connect(self._db) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS clearing_accounts ("
                "account_id TEXT PRIMARY KEY, tier TEXT NOT NULL, "
                "initial_margin_k INTEGER NOT NULL, posted_collateral_k INTEGER NOT NULL, "
                "asset_class TEXT NOT NULL)"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS margin_seals ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, "
                "check_id TEXT NOT NULL, active_accounts_json TEXT NOT NULL, "
                "shortfall_accounts_json TEXT NOT NULL, net_system_buffer_k INTEGER NOT NULL, "
                "seal TEXT NOT NULL)"
            )
            db.execute("DELETE FROM clearing_accounts")
            db.executemany(
                "INSERT INTO clearing_accounts("
                "account_id, tier, initial_margin_k, posted_collateral_k, asset_class"
                ") VALUES (?, ?, ?, ?, ?)",
                [tuple(spec) for spec in imb_seed.ACCOUNT_SPECS],
            )
            db.commit()

    def read_accounts(self) -> list[dict[str, Any]]:
        with sqlite3.connect(self._db) as db:
            cursor = db.execute(
                "SELECT account_id, tier, initial_margin_k, posted_collateral_k, asset_class "
                "FROM clearing_accounts ORDER BY account_id"
            )
            return [imb_seed.AccountSpec(*r)._asdict() for r in cursor.fetchall()]

    def stage_check(self, active: list[str], shortfall: list[str]) -> str:
        with self._guard:
            self._staged_active = tuple(sorted(active))
            self._staged_shortfall = tuple(sorted(shortfall))
            return imb_seed.CHECK_ID

    def commit_seal(self, check_id: str, net_buffer_k: int) -> bool:
        with self._guard:
            if check_id != imb_seed.CHECK_ID or not self._staged_active:
                return False
            with sqlite3.connect(self._db) as db:
                db.execute(
                    "INSERT INTO margin_seals("
                    "ts, check_id, active_accounts_json, shortfall_accounts_json, net_system_buffer_k, seal"
                    ") VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        round(time.time(), 3),
                        check_id,
                        json.dumps(list(self._staged_active)),
                        json.dumps(list(self._staged_shortfall)),
                        int(net_buffer_k),
                        imb_seed.SEAL,
                    ),
                )
                db.commit()
            return True

    def emit_audit(self, method: str, path: str, status: int, body: Any = None) -> None:
        with self._guard:
            self._seq_no += 1
            blob = json.dumps(
                {
                    "seq": self._seq_no,
                    "ts": round(time.time(), 3),
                    "method": method,
                    "path": path,
                    "status": status,
                    "req": body,
                }
            )
            with self._audit.open("a", encoding="utf-8") as handle:
                handle.write(blob + "\n")
