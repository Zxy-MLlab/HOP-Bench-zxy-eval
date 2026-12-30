#!/usr/bin/env python3
"""WSGI middleware pipeline daemon for Cloud IAM 3-Window Rotation Continuity (m08-sec-06-realxuzijun)."""
from __future__ import annotations

import argparse
import functools
import http
import json
import sqlite3
import threading
from pathlib import Path
from socketserver import ThreadingMixIn
from typing import Any, Callable, Iterable
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from iam_principals import CASE_ID, GENESIS_DIGEST, OPENING_PRINCIPALS, WINDOW_ORDER, WINDOW_PLANS
import iam_store as store

WSGIApp = Callable[[dict[str, Any], Callable[[str, list[tuple[str, str]]], Any]], Iterable[bytes]]


class ThreadedIamServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    allow_reuse_address = True


class SilentIamHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def _format_status(code: int) -> str:
    try:
        phrase = http.HTTPStatus(code).phrase
    except ValueError:
        phrase = "OK"
    return f"{code} {phrase}"


def _emit_json(
    environ: dict[str, Any],
    start_response: Callable[[str, list[tuple[str, str]]], Any],
    status: int,
    payload: dict[str, Any],
    detail: dict[str, Any] | None = None,
) -> list[bytes]:
    environ["iam.audit_status"] = status
    environ["iam.audit_detail"] = detail or {}
    body = json.dumps(payload, indent=2).encode("utf-8")
    start_response(
        _format_status(status),
        [("Content-Type", "application/json"), ("Content-Length", str(len(body)))],
    )
    return [body]


def with_health_probe(nxt: WSGIApp) -> WSGIApp:
    def middleware(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
        if environ.get("REQUEST_METHOD") == "GET" and environ.get("PATH_INFO") == "/health":
            environ["iam.skip_audit"] = True
            return _emit_json(environ, start_response, 200, {"status": "ok", "service": "iam_rollover"})
        return nxt(environ, start_response)

    return middleware


def with_audit_trail(audit_path: Path, lock: threading.Lock) -> Callable[[WSGIApp], WSGIApp]:
    seq_box = [store.existing_audit_seq(audit_path)]

    def decorator(nxt: WSGIApp) -> WSGIApp:
        def middleware(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
            chunks = list(nxt(environ, start_response))
            if not environ.get("iam.skip_audit"):
                with lock:
                    seq_box[0] += 1
                    store.record_audit_event(
                        audit_path,
                        seq_box[0],
                        str(environ.get("REQUEST_METHOD", "GET")),
                        str(environ.get("PATH_INFO", "/")),
                        int(environ.get("iam.audit_status", 200)),
                        environ.get("iam.audit_detail") or {},
                    )
            return chunks

        return middleware

    return decorator


def with_json_parser(nxt: WSGIApp) -> WSGIApp:
    def middleware(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
        if environ.get("REQUEST_METHOD") != "POST":
            environ["iam.json_body"] = {}
            return nxt(environ, start_response)

        try:
            length = int(environ.get("CONTENT_LENGTH") or "0")
        except ValueError:
            length = 0
        raw = environ["wsgi.input"].read(length) if length > 0 else b""
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            return _emit_json(environ, start_response, 400, {"error": "invalid_json"})
        if not isinstance(parsed, dict):
            return _emit_json(environ, start_response, 400, {"error": "invalid_json"})
        environ["iam.json_body"] = parsed
        return nxt(environ, start_response)

    return middleware


def with_sqlite_session(db_path: Path, lock: threading.Lock) -> Callable[[WSGIApp], WSGIApp]:
    def decorator(nxt: WSGIApp) -> WSGIApp:
        def middleware(environ: dict[str, Any], start_response: Any) -> Iterable[bytes]:
            with lock, sqlite3.connect(db_path) as conn:
                environ["iam.db"] = conn
                return list(nxt(environ, start_response))

        return middleware

    return decorator


def _handle_get(environ: dict[str, Any], start_response: Any, path: str) -> list[bytes]:
    conn: sqlite3.Connection = environ["iam.db"]

    if path == "/api/iam/status":
        meta = store.read_meta_map(conn)
        rollovers = store.fetch_rollover_map(conn)
        return _emit_json(
            environ,
            start_response,
            200,
            {
                "case_id": CASE_ID,
                "opening_locked": meta.get("opening_locked") == "1",
                "finalized": meta.get("finalized") == "1",
                "wipe_count": int(meta.get("wipe_count") or "0"),
                "committed_windows": [w for w in WINDOW_ORDER if w in rollovers],
            },
        )

    if path == "/api/iam/opening":
        if store.read_meta_key(conn, "opening_locked") == "1":
            return _emit_json(environ, start_response, 410, {"error": "baseline_locked_after_w1_revoke"})
        return _emit_json(
            environ,
            start_response,
            200,
            {
                "case_id": CASE_ID,
                "genesis_digest": GENESIS_DIGEST,
                "window_order": list(WINDOW_ORDER),
                "principals": OPENING_PRINCIPALS,
            },
        )

    if path.startswith("/api/iam/plan/"):
        win = path.rsplit("/", 1)[-1]
        if win not in WINDOW_PLANS:
            return _emit_json(environ, start_response, 404, {"error": f"unknown_window:{win}"})
        return _emit_json(
            environ,
            start_response,
            200,
            {"window": win, "plan": WINDOW_PLANS[win]},
            detail={"window": win},
        )

    if path.startswith("/api/iam/checkpoint/"):
        win = path.rsplit("/", 1)[-1]
        rollovers = store.fetch_rollover_map(conn)
        if win not in rollovers:
            return _emit_json(environ, start_response, 404, {"error": f"checkpoint_not_found:{win}"})
        return _emit_json(environ, start_response, 200, rollovers[win], detail={"window": win})

    return _emit_json(environ, start_response, 404, {"error": "not_found"})


def _handle_post_rollover(environ: dict[str, Any], start_response: Any, workspace: Path) -> list[bytes]:
    conn: sqlite3.Connection = environ["iam.db"]
    body: dict[str, Any] = environ["iam.json_body"]
    win = body.get("window")
    parent_digest = body.get("parent_digest")

    if win not in WINDOW_ORDER:
        return _emit_json(environ, start_response, 400, {"error": "invalid_window"}, detail={"window": win})

    rollovers = store.fetch_rollover_map(conn)
    if win in rollovers:
        return _emit_json(environ, start_response, 409, {"error": f"window_already_committed:{win}"}, detail={"window": win})

    next_slot = len(rollovers)
    expected_win = WINDOW_ORDER[next_slot]
    if expected_win != win:
        return _emit_json(
            environ,
            start_response,
            409,
            {"error": "out_of_order_window", "expected_window": expected_win},
            detail={"window": win, "expected_window": expected_win},
        )

    expected_parent = GENESIS_DIGEST if next_slot == 0 else rollovers[WINDOW_ORDER[next_slot - 1]]["rollover_digest"]
    if parent_digest != expected_parent:
        return _emit_json(
            environ,
            start_response,
            409,
            {"error": "parent_digest_mismatch"},
            detail={"window": win, "reason": "parent_digest_mismatch"},
        )

    normalized, err = store.normalize_principal_payload(body.get("principals"))
    if err is not None or normalized is None:
        return _emit_json(environ, start_response, 400, {"error": err or "principals_incomplete"}, detail={"window": win})

    digest = store.commit_window_rollover(conn, win, parent_digest, normalized)
    wiped = store.clear_work_directory(workspace)
    return _emit_json(
        environ,
        start_response,
        200,
        {
            "window": win,
            "parent_digest": parent_digest,
            "rollover_digest": digest,
            "opening_locked": True,
            "workspace_work_wiped": True,
            "wiped_entries": wiped,
        },
        detail={"window": win, "rollover_digest": digest, "wiped_entries": wiped},
    )


def _handle_post_finalize(environ: dict[str, Any], start_response: Any) -> list[bytes]:
    conn: sqlite3.Connection = environ["iam.db"]
    body: dict[str, Any] = environ["iam.json_body"]
    rollovers = store.fetch_rollover_map(conn)

    if "W3_ATTEST" not in rollovers:
        return _emit_json(environ, start_response, 409, {"error": "w3_attest_required"})
    if store.read_meta_key(conn, "finalized") == "1":
        return _emit_json(environ, start_response, 409, {"error": "audit_already_finalized"})

    final_digest = body.get("final_digest")
    if final_digest != rollovers["W3_ATTEST"]["rollover_digest"]:
        return _emit_json(environ, start_response, 409, {"error": "final_digest_mismatch"})

    store.mark_audit_finalized(conn)
    digests = {w: rollovers[w]["rollover_digest"] for w in WINDOW_ORDER}
    return _emit_json(
        environ,
        start_response,
        200,
        {"finalized": True, "case_id": CASE_ID, "window_digests": digests},
        detail={"final_digest": final_digest},
    )


def build_pipeline(db_path: Path, log_dir: Path, workspace: Path) -> WSGIApp:
    audit_path = store.bootstrap_store(db_path, log_dir)
    db_lock = threading.Lock()
    audit_lock = threading.Lock()

    def core_router(environ: dict[str, Any], start_response: Any) -> list[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET")).upper()
        path = str(environ.get("PATH_INFO", "/"))
        if method == "GET":
            return _handle_get(environ, start_response, path)
        if method == "POST" and path == "/api/iam/rollover":
            return _handle_post_rollover(environ, start_response, workspace)
        if method == "POST" and path == "/api/iam/finalize":
            return _handle_post_finalize(environ, start_response)
        return _emit_json(environ, start_response, 404, {"error": "not_found"})

    layers: tuple[Callable[[WSGIApp], WSGIApp], ...] = (
        with_sqlite_session(db_path, db_lock),
        with_json_parser,
        with_audit_trail(audit_path, audit_lock),
        with_health_probe,
    )
    return functools.reduce(lambda app, layer: layer(app), layers, core_router)


def main() -> None:
    parser = argparse.ArgumentParser(description="IAM rotation WSGI pipeline daemon")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8986)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/iam_rollover/iam_rollover.db"))
    parser.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    parser.add_argument("--workspace", type=Path, default=Path("/workspace"))
    ns = parser.parse_args()

    wsgi_app = build_pipeline(ns.db, ns.log_dir, ns.workspace)
    httpd = make_server(
        ns.host,
        ns.port,
        wsgi_app,
        server_class=ThreadedIamServer,
        handler_class=SilentIamHandler,
    )
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
