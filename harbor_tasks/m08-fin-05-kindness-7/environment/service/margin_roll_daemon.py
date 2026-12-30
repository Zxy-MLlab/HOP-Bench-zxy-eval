#!/usr/bin/env python3
"""Root-isolated HTTP+SQLite daemon for Derivatives Margin Call Rollover (m08-fin-05-kindness-7).

Architecture: Abstract RolloverStore (ABC) backed by SQLite, a decorator-driven
path-template MicroRouter with middleware auditing, and composable validator
functions for margin rollover transitions.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import argparse
from dataclasses import dataclass, field
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

import margin_roll_catalog as C


@dataclass(frozen=True)
class RequestContext:
    method: str
    path: str
    params: dict[str, str] = field(default_factory=dict)
    body: dict[str, Any] | None = None


@dataclass(frozen=True)
class HttpResult:
    status: int
    payload: dict[str, Any]
    auditable: bool = True


class RolloverStore(ABC):
    """Abstract persistence contract for multi-session margin rollover state."""

    @abstractmethod
    def active_session_index(self) -> int:
        raise NotImplementedError

    @abstractmethod
    def fetch_checkpoint(self, session: str) -> dict[str, Any] | None:
        raise NotImplementedError

    @abstractmethod
    def persist_handoff(
        self,
        session: str,
        canonical_json: str,
        digest: str,
        parent_digest: str,
        next_index: int,
    ) -> None:
        raise NotImplementedError

    @abstractmethod
    def seal_rollover(self) -> None:
        raise NotImplementedError


class SqliteRolloverStore(RolloverStore):
    def __init__(self, db_path: Path):
        self._db_path = db_path
        self._mu = threading.Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._mu, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS session_checkpoints ("
                "session TEXT PRIMARY KEY, margin_json TEXT NOT NULL, "
                "digest TEXT NOT NULL, parent_digest TEXT NOT NULL)"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS rollover_state (k TEXT PRIMARY KEY, v TEXT NOT NULL)"
            )
            conn.execute("INSERT OR IGNORE INTO rollover_state VALUES ('active_idx', '0')")
            conn.execute("INSERT OR IGNORE INTO rollover_state VALUES ('sealed', '0')")
            conn.commit()

    def active_session_index(self) -> int:
        with self._mu, sqlite3.connect(self._db_path) as conn:
            row = conn.execute("SELECT v FROM rollover_state WHERE k='active_idx'").fetchone()
            return int(row[0])

    def fetch_checkpoint(self, session: str) -> dict[str, Any] | None:
        with self._mu, sqlite3.connect(self._db_path) as conn:
            row = conn.execute(
                "SELECT margin_json, digest, parent_digest FROM session_checkpoints WHERE session=?",
                (session,),
            ).fetchone()
        if row is None:
            return None
        return {
            "margin_usd": json.loads(row[0]),
            "digest": row[1],
            "parent_digest": row[2],
        }

    def persist_handoff(
        self,
        session: str,
        canonical_json: str,
        digest: str,
        parent_digest: str,
        next_index: int,
    ) -> None:
        with self._mu, sqlite3.connect(self._db_path) as conn:
            conn.execute(
                "INSERT OR REPLACE INTO session_checkpoints VALUES (?, ?, ?, ?)",
                (session, canonical_json, digest, parent_digest),
            )
            conn.execute(
                "UPDATE rollover_state SET v=? WHERE k='active_idx'",
                (str(next_index),),
            )
            conn.commit()

    def seal_rollover(self) -> None:
        with self._mu, sqlite3.connect(self._db_path) as conn:
            conn.execute("UPDATE rollover_state SET v='1' WHERE k='sealed'")
            conn.commit()


class RolloverAuditMiddleware:
    """Middleware recording every non-health request/response pair as JSONL."""

    def __init__(self, log_dir: Path):
        log_dir.mkdir(parents=True, exist_ok=True)
        self._audit_path = log_dir / "margin_roll_audit.jsonl"
        self._mu = threading.Lock()
        self._seq = 0

    def wrap(
        self,
        ctx: RequestContext,
        nxt: Callable[[RequestContext], HttpResult],
    ) -> HttpResult:
        result = nxt(ctx)
        if result.auditable and ctx.path != "/health":
            with self._mu:
                self._seq += 1
                record = {
                    "seq": self._seq,
                    "ts": round(time.time(), 3),
                    "method": ctx.method,
                    "path": ctx.path,
                    "status": result.status,
                    "req": ctx.body,
                }
                with self._audit_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, sort_keys=True) + "\n")
        return result


class MicroRouter:
    """Lightweight template router supporting static segments and :param placeholders."""

    def __init__(self) -> None:
        self._table: list[tuple[str, list[str], Callable[[RequestContext], HttpResult]]] = []

    def add(self, method: str, template: str) -> Callable[[Callable[[RequestContext], HttpResult]], Callable[[RequestContext], HttpResult]]:
        tokens = [tok for tok in template.strip("/").split("/") if tok]

        def decorator(fn: Callable[[RequestContext], HttpResult]) -> Callable[[RequestContext], HttpResult]:
            self._table.append((method.upper(), tokens, fn))
            return fn

        return decorator

    def route(self, ctx: RequestContext) -> HttpResult:
        incoming = [seg for seg in ctx.path.strip("/").split("/") if seg]
        for method, pattern_tokens, handler in self._table:
            if method != ctx.method or len(pattern_tokens) != len(incoming):
                continue
            captured: dict[str, str] = {}
            matched = True
            for spec, actual in zip(pattern_tokens, incoming):
                if spec.startswith(":"):
                    captured[spec[1:]] = actual
                elif spec != actual:
                    matched = False
                    break
            if matched:
                bound_ctx = RequestContext(
                    method=ctx.method,
                    path=ctx.path,
                    params=captured,
                    body=ctx.body,
                )
                return handler(bound_ctx)
        return HttpResult(404, {"error": "not_found"})


def is_valid_margin_book(candidate: Any) -> bool:
    if not isinstance(candidate, dict):
        return False
    if set(candidate.keys()) != set(C.OPENING_MARGIN_USD.keys()):
        return False
    return all(isinstance(v, int) and not isinstance(v, bool) for v in candidate.values())


def sweep_ephemeral_workspace(workspace: Path) -> None:
    work_dir = workspace / "work"
    if not work_dir.exists():
        return
    for child in list(work_dir.iterdir()):
        if child.is_dir():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink(missing_ok=True)


def compose_application(
    store: RolloverStore,
    audit_mw: RolloverAuditMiddleware,
    workspace: Path,
) -> Callable[[RequestContext], HttpResult]:
    router = MicroRouter()
    expected_sessions = tuple(C.SESSIONS)

    @router.add("GET", "/health")
    def handle_health(_ctx: RequestContext) -> HttpResult:
        return HttpResult(200, {"ok": True, "service": "margin_roll"}, auditable=False)

    @router.add("GET", "/opening")
    def handle_opening(_ctx: RequestContext) -> HttpResult:
        if store.active_session_index() > 0:
            return HttpResult(403, {"error": "opening_locked_after_asia_handoff"})
        return HttpResult(
            200,
            {
                "session": "ASIA",
                "opening_margin_usd": C.OPENING_MARGIN_USD,
                "im_floor_usd": C.IM_FLOOR_USD,
            },
        )

    @router.add("GET", "/session/:name")
    def handle_session_events(ctx: RequestContext) -> HttpResult:
        sess = ctx.params["name"].upper()
        if sess not in expected_sessions:
            return HttpResult(404, {"error": "unknown_session"})
        idx = store.active_session_index()
        if expected_sessions.index(sess) != idx:
            active = expected_sessions[idx] if idx < len(expected_sessions) else "CLOSED"
            return HttpResult(403, {"error": "session_not_active", "active_session": active})
        return HttpResult(200, {"session": sess, "events": C.SESSION_EVENTS[sess]})

    @router.add("GET", "/checkpoint/:name")
    def handle_checkpoint(ctx: RequestContext) -> HttpResult:
        sess = ctx.params["name"].upper()
        snap = store.fetch_checkpoint(sess)
        if snap is None:
            return HttpResult(404, {"error": "checkpoint_not_found"})
        return HttpResult(
            200,
            {
                "session": sess,
                "margin_usd": snap["margin_usd"],
                "im_floor_usd": C.IM_FLOOR_USD,
                "digest": snap["digest"],
                "parent_digest": snap["parent_digest"],
            },
        )

    @router.add("POST", "/handoff")
    def handle_handoff(ctx: RequestContext) -> HttpResult:
        body = ctx.body or {}
        idx = store.active_session_index()
        if idx >= len(expected_sessions):
            return HttpResult(409, {"error": "all_sessions_handed_off"})

        sess = expected_sessions[idx]
        margins = body.get("margin_usd")
        if not is_valid_margin_book(margins):
            return HttpResult(400, {"error": "margin_usd_must_contain_8_integer_accounts"})

        parent_dg = ""
        if idx > 0:
            prev_sess = expected_sessions[idx - 1]
            prev_snap = store.fetch_checkpoint(prev_sess)
            expected_dg = prev_snap["digest"] if prev_snap is not None else None
            if body.get("parent_digest") != expected_dg:
                return HttpResult(
                    403,
                    {"error": "invalid_or_missing_parent_digest", "expected_from": prev_sess},
                )
            parent_dg = expected_dg

        canonical = json.dumps(margins, sort_keys=True)
        digest = hashlib.sha256(
            f"{C.TASK_ID}:{sess}:{parent_dg}:{canonical}".encode("utf-8")
        ).hexdigest()[:16]
        store.persist_handoff(sess, canonical, digest, parent_dg, idx + 1)
        sweep_ephemeral_workspace(workspace)
        next_sess = expected_sessions[idx + 1] if idx + 1 < len(expected_sessions) else "READY_TO_FINALIZE"
        return HttpResult(
            200,
            {
                "handed_off": sess,
                "digest": digest,
                "next_session": next_sess,
                "workspace_work_wiped": True,
                "opening_locked": True,
            },
        )

    @router.add("POST", "/finalize")
    def handle_finalize(ctx: RequestContext) -> HttpResult:
        body = ctx.body or {}
        idx = store.active_session_index()
        if idx < len(expected_sessions):
            return HttpResult(
                409,
                {"error": "sessions_incomplete", "active_session": expected_sessions[idx]},
            )
        ny_snap = store.fetch_checkpoint("NY")
        if ny_snap is None or body.get("final_digest") != ny_snap["digest"]:
            return HttpResult(403, {"error": "final_digest_mismatch"})
        store.seal_rollover()
        return HttpResult(
            200,
            {
                "status": "SEALED",
                "rollover_seal": C.ROLLOVER_SEAL,
                "final_digest": ny_snap["digest"],
            },
        )

    def pipeline(ctx: RequestContext) -> HttpResult:
        return audit_mw.wrap(ctx, router.route)

    return pipeline


class MarginDaemonServer(ThreadingHTTPServer):
    def __init__(self, addr: tuple[str, int], app: Callable[[RequestContext], HttpResult]):
        self.app = app
        super().__init__(addr, MarginDaemonHandler)


class MarginDaemonHandler(BaseHTTPRequestHandler):
    server: MarginDaemonServer

    def log_message(self, fmt: str, *args: Any) -> None:
        return

    def _parse_json_body(self) -> dict[str, Any]:
        raw_len = int(self.headers.get("Content-Length", "0"))
        if raw_len <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(raw_len).decode("utf-8"))
        except Exception:
            return {}

    def _dispatch(self, method: str) -> None:
        path = urlparse(self.path).path
        body = self._parse_json_body() if method == "POST" else None
        result = self.server.app(RequestContext(method=method, path=path, body=body))
        encoded = json.dumps(result.payload, sort_keys=True).encode("utf-8")
        self.send_response(result.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")


def main() -> None:
    ap = argparse.ArgumentParser(description="Derivatives Margin Call Rollover Daemon")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8976)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--log-dir", type=Path, required=True)
    ap.add_argument("--workspace", type=Path, required=True)
    args = ap.parse_args()

    store = SqliteRolloverStore(args.db)
    audit_mw = RolloverAuditMiddleware(args.log_dir)
    app = compose_application(store, audit_mw, args.workspace)
    httpd = MarginDaemonServer((args.host, args.port), app)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
