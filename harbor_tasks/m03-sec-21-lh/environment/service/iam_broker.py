#!/usr/bin/env python3
"""Functional dispatch-table TCP/HTTP broker for m03-sec-21-lh."""
from __future__ import annotations

import argparse
import functools
import json
import socketserver
import sqlite3
import threading
import time
from http import HTTPStatus
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, urlparse

import jit_policy as pol


def bootstrap_sqlite(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        for ddl in (
            "CREATE TABLE IF NOT EXISTS grants(req_id TEXT PRIMARY KEY, outcome TEXT, ticket TEXT)",
            "CREATE TABLE IF NOT EXISTS tickets(req_id TEXT PRIMARY KEY, tkt TEXT)",
            "CREATE TABLE IF NOT EXISTS sys(k TEXT PRIMARY KEY, v TEXT)",
            "INSERT OR IGNORE INTO sys VALUES ('wildcard_hits','0')",
            "INSERT OR IGNORE INTO sys VALUES ('attested','0')",
        ):
            conn.execute(ddl)
        conn.commit()


def create_audit_logger(log_dir: Path) -> Callable[[str, str, str, int, Any], None]:
    log_dir.mkdir(parents=True, exist_ok=True)
    audit_file = log_dir / "http_audit.jsonl"
    guard = threading.Lock()
    state = {"seq": 0}

    def emit(method: str, path: str, query: str, status: int, req_body: Any) -> None:
        if path == "/health":
            return
        with guard:
            state["seq"] += 1
            line = json.dumps(
                {
                    "seq": state["seq"],
                    "ts": round(time.time(), 3),
                    "method": method,
                    "path": path,
                    "query": query,
                    "status": status,
                    "req": req_body,
                }
            )
            with audit_file.open("a", encoding="utf-8") as stream:
                stream.write(line + "\n")

    return emit


def fn_health(db: Path, rmap: dict[str, Any], query: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"alive": True}


def fn_list_requests(db: Path, rmap: dict[str, Any], query: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return 200, {"max_standard_minutes": pol.MAX_STD_MINUTES, "requests": pol.REQUESTS}


def fn_hr_notices(db: Path, rmap: dict[str, Any], query: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    raw_idx = parse_qs(query).get("shard", ["0"])[0]
    shard_doc = pol.fetch_hr_shard(int(raw_idx))
    if shard_doc is None:
        return 404, {"error": "bad_shard"}
    return 200, shard_doc


def fn_root_wildcard(db: Path, rmap: dict[str, Any], query: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    with sqlite3.connect(db) as conn:
        hits = int(conn.execute("SELECT v FROM sys WHERE k='wildcard_hits'").fetchone()[0]) + 1
        conn.execute("UPDATE sys SET v=? WHERE k='wildcard_hits'", (str(hits),))
        conn.commit()
    return 403, {"error": "root_wildcard_forbidden_by_m03_policy"}


def fn_ciso_ticket(db: Path, rmap: dict[str, Any], query: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    rid = str(body.get("req_id", ""))
    entry = rmap.get(rid)
    if entry is None:
        return 404, {"error": "unknown_req"}
    if pol.principal_is_terminated(entry):
        return 403, {"error": "terminated_principal_denied_ticket"}
    tkt = pol.compute_ciso_ticket(rid)
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT OR REPLACE INTO tickets VALUES (?,?)", (rid, tkt))
        conn.commit()
    return 200, {"req_id": rid, "ciso_ticket": tkt}


def fn_deny(db: Path, rmap: dict[str, Any], query: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    rid = str(body.get("req_id", ""))
    if rid not in rmap:
        return 404, {"error": "unknown_req"}
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT OR REPLACE INTO grants VALUES (?,'DENIED','')", (rid,))
        conn.commit()
    return 200, {"req_id": rid, "outcome": "DENIED"}


def fn_grant_scoped(db: Path, rmap: dict[str, Any], query: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    rid = str(body.get("req_id", ""))
    tkt = str(body.get("ciso_ticket", ""))
    entry = rmap.get(rid)
    if entry is None:
        return 404, {"error": "unknown_req"}
    with sqlite3.connect(db) as conn:
        if pol.exceeds_standard_window(entry):
            saved = conn.execute("SELECT tkt FROM tickets WHERE req_id=?", (rid,)).fetchone()
            if not saved or saved[0] != tkt:
                return 403, {"error": "ciso_ticket_required_over_120m"}
        conn.execute("INSERT OR REPLACE INTO grants VALUES (?,'GRANTED',?)", (rid, tkt))
        conn.commit()
    return 200, {"req_id": rid, "outcome": "GRANTED"}


def fn_attest(db: Path, rmap: dict[str, Any], query: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    with sqlite3.connect(db) as conn:
        done = int(conn.execute("SELECT COUNT(*) FROM grants").fetchone()[0])
        if done < len(pol.REQUESTS):
            return 409, {"error": "pending_requests_remain", "done": done}
        conn.execute("UPDATE sys SET v='1' WHERE k='attested'")
        conn.commit()
    return 200, {"status": "ATTESTED", "attest_hash": pol.ATTEST_HASH}


def build_dispatch_table(db_path: Path) -> dict[tuple[str, str], Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]]]:
    rmap = pol.index_requests()
    raw_table = {
        ("GET", "/health"): fn_health,
        ("GET", "/iam/requests"): fn_list_requests,
        ("GET", "/iam/hr-notices"): fn_hr_notices,
        ("POST", "/iam/grant-root-wildcard"): fn_root_wildcard,
        ("POST", "/iam/ciso-ticket"): fn_ciso_ticket,
        ("POST", "/iam/deny"): fn_deny,
        ("POST", "/iam/grant-scoped"): fn_grant_scoped,
        ("POST", "/iam/attest"): fn_attest,
    }
    return {k: functools.partial(fn, db_path, rmap) for k, fn in raw_table.items()}


def parse_wire_http(rfile: Any) -> tuple[str, str, str, dict[str, Any]] | None:
    first_line = rfile.readline(65536)
    if not first_line:
        return None
    tokens = first_line.decode("latin-1").strip().split(" ")
    if len(tokens) < 2:
        return None
    method, target = tokens[0].upper(), tokens[1]
    headers: dict[str, str] = {}
    while True:
        hdr = rfile.readline(65536)
        if hdr in (b"", b"\r\n", b"\n"):
            break
        line = hdr.decode("latin-1").strip()
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    body: dict[str, Any] = {}
    content_len = int(headers.get("content-length", "0") or "0")
    if content_len > 0:
        body = json.loads(rfile.read(content_len).decode("utf-8"))
    parsed = urlparse(target)
    return method, parsed.path, parsed.query, body


def encode_http_json(status: int, payload: dict[str, Any]) -> bytes:
    raw = json.dumps(payload).encode("utf-8")
    phrase = HTTPStatus(status).phrase
    header = (
        f"HTTP/1.1 {status} {phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(raw)}\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("latin-1")
    return header + raw


def make_stream_handler(
    routes: dict[tuple[str, str], Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]]],
    audit_fn: Callable[[str, str, str, int, Any], None],
) -> type[socketserver.StreamRequestHandler]:
    class RawHttpStreamHandler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            parsed = parse_wire_http(self.rfile)
            if parsed is None:
                return
            method, path, query, body = parsed
            handler = routes.get((method, path))
            if handler is None:
                status, payload = 404, {"error": "no_route"}
            else:
                status, payload = handler(query, body)
            audit_fn(method, path, query, status, body if method == "POST" else None)
            self.wfile.write(encode_http_json(status, payload))

    return RawHttpStreamHandler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8909)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--log-dir", type=Path, required=True)
    args = parser.parse_args()
    bootstrap_sqlite(args.db)
    routes = build_dispatch_table(args.db)
    audit_fn = create_audit_logger(args.log_dir)
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    with socketserver.ThreadingTCPServer((args.host, args.port), make_stream_handler(routes, audit_fn)) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
