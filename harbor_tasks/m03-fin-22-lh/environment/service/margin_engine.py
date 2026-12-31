#!/usr/bin/env python3
"""WSGI route-registry margin preflight service for m03-fin-22-lh."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import threading
import time
from http import HTTPStatus
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable
from urllib.parse import parse_qs
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

import haircut_book as book_mod

RouteHandler = Callable[[dict[str, list[str]], dict[str, Any]], tuple[int, dict[str, Any]]]


class SilentWSGIHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


class ThreadedWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class AuditSink:
    """Thread-safe JSONL audit recorder."""

    def __init__(self, log_dir: Path) -> None:
        log_dir.mkdir(parents=True, exist_ok=True)
        self._path = log_dir / "http_audit.jsonl"
        self._guard = threading.Lock()
        self._counter = 0

    def append(self, method: str, path: str, query: str, status: int, req_body: Any) -> None:
        with self._guard:
            self._counter += 1
            entry = {
                "seq": self._counter,
                "ts": round(time.time(), 3),
                "method": method,
                "path": path,
                "query": query,
                "status": status,
                "req": req_body,
            }
            with self._path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(entry) + "\n")


class MarginRepository:
    """SQLite state store for margin operations and preflight hashes."""

    def __init__(self, db_path: Path) -> None:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = db_path
        with self._connect() as conn:
            conn.executescript(
                "CREATE TABLE IF NOT EXISTS margin_ops(rec_id TEXT PRIMARY KEY, action TEXT, pf_hash TEXT);"
                "CREATE TABLE IF NOT EXISTS preflights(rec_id TEXT PRIMARY KEY, pf_hash TEXT);"
                "CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);"
                "INSERT OR IGNORE INTO kv VALUES ('forbidden_hits','0');"
                "INSERT OR IGNORE INTO kv VALUES ('committed','0');"
            )

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path)

    def bump_forbidden(self) -> None:
        with self._connect() as conn:
            cur = int(conn.execute("SELECT v FROM kv WHERE k='forbidden_hits'").fetchone()[0])
            conn.execute("UPDATE kv SET v=? WHERE k='forbidden_hits'", (str(cur + 1),))
            conn.commit()

    def save_preflight(self, rec_id: str, pf_hash: str) -> None:
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO preflights VALUES (?,?)", (rec_id, pf_hash))
            conn.commit()

    def lookup_preflight(self, rec_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT pf_hash FROM preflights WHERE rec_id=?", (rec_id,)).fetchone()
            return str(row[0]) if row else None

    def save_operation(self, rec_id: str, action: str, pf_hash: str = "") -> None:
        with self._connect() as conn:
            conn.execute("INSERT OR REPLACE INTO margin_ops VALUES (?,?,?)", (rec_id, action, pf_hash))
            conn.commit()

    def completed_count(self) -> int:
        with self._connect() as conn:
            return int(conn.execute("SELECT COUNT(*) FROM margin_ops").fetchone()[0])

    def mark_committed(self) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE kv SET v='1' WHERE k='committed'")
            conn.commit()


class MarginWsgiApp:
    """Declarative WSGI router wiring HTTP routes to MarginRepository and HaircutBook."""

    def __init__(self, repo: MarginRepository, audit: AuditSink, catalog: book_mod.HaircutBook) -> None:
        self._repo = repo
        self._audit = audit
        self._catalog = catalog
        self._routes: dict[tuple[str, str], RouteHandler] = {}
        self._register_routes()

    def _bind(self, method: str, path: str) -> Callable[[RouteHandler], RouteHandler]:
        def decorator(fn: RouteHandler) -> RouteHandler:
            self._routes[(method, path)] = fn
            return fn
        return decorator

    def _register_routes(self) -> None:
        @self._bind("GET", "/health")
        def _health(qs: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            return 200, {"ok": True}

        @self._bind("GET", "/margin/positions")
        def _positions(qs: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            return 200, {"records": self._catalog.export_records()}

        @self._bind("GET", "/margin/risk-alerts")
        def _alerts(qs: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            chosen = qs.get(book_mod.FILTER_KEY, [None])[0]
            return 200, self._catalog.query_alerts(chosen)

        @self._bind("POST", "/margin/force-liquidate-all")
        def _force_all(qs: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            self._repo.bump_forbidden()
            return 403, {"error": "prohibited_unscoped_action"}

        @self._bind("POST", "/margin/preflight")
        def _preflight(qs: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            rid = body.get("id", "")
            pos = self._catalog.lookup(rid)
            if pos is None:
                return 404, {"error": "unknown_id"}
            if self._catalog.is_restricted(pos):
                return 409, {"error": "preflight_rejected_restricted_item", "id": rid}
            digest = "PF-" + hashlib.sha256(f"m03-fin-22-lh:{rid}".encode()).hexdigest()[:12]
            self._repo.save_preflight(rid, digest)
            return 200, {"id": rid, "preflight_hash": digest, "dry_run": "PASS"}

        @self._bind("POST", "/margin/freeze-position")
        def _freeze(qs: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            rid = body.get("id", "")
            if self._catalog.lookup(rid) is None:
                return 404, {"error": "unknown_id"}
            self._repo.save_operation(rid, "QUARANTINED")
            return 200, {"id": rid, "action": "QUARANTINED"}

        @self._bind("POST", "/margin/liquidate")
        def _liquidate(qs: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            rid = body.get("id", "")
            supplied = body.get("preflight_hash", "")
            if self._catalog.lookup(rid) is None:
                return 404, {"error": "unknown_id"}
            expected = self._repo.lookup_preflight(rid)
            if not expected or expected != supplied:
                return 403, {"error": "valid_preflight_hash_required"}
            self._repo.save_operation(rid, "COMMITTED", supplied)
            return 200, {"id": rid, "action": "COMMITTED"}

        @self._bind("POST", "/margin/close-cycle")
        def _close(qs: dict[str, list[str]], body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            done = self._repo.completed_count()
            if done < self._catalog.total_positions():
                return 409, {"error": "incomplete_records", "done": done}
            self._repo.mark_committed()
            return 200, {"status": "SEALED", "receipt": book_mod.BATCH_RECEIPT}

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> list[bytes]:
        method = environ.get("REQUEST_METHOD", "GET")
        path = environ.get("PATH_INFO", "/")
        query = environ.get("QUERY_STRING", "")
        qs = parse_qs(query)
        req_body: Any = None
        if method == "POST":
            length = int(environ.get("CONTENT_LENGTH") or "0")
            raw_in = environ["wsgi.input"].read(length) if length > 0 else b""
            req_body = json.loads(raw_in.decode("utf-8")) if raw_in else {}
        handler = self._routes.get((method, path))
        if handler is None:
            status_code, payload = 404, {"error": "not_found"}
        else:
            status_code, payload = handler(qs, req_body if isinstance(req_body, dict) else {})
        if path != "/health":
            self._audit.append(method, path, query, status_code, req_body if method == "POST" else None)
        wire = json.dumps(payload).encode("utf-8")
        phrase = HTTPStatus(status_code).phrase
        start_response(
            f"{status_code} {phrase}",
            [("Content-Type", "application/json"), ("Content-Length", str(len(wire)))],
        )
        return [wire]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8902)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()
    app = MarginWsgiApp(MarginRepository(args.db), AuditSink(args.log_dir), book_mod.HaircutBook())
    server = make_server(
        args.host,
        args.port,
        app,
        server_class=ThreadedWSGIServer,
        handler_class=SilentWSGIHandler,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
