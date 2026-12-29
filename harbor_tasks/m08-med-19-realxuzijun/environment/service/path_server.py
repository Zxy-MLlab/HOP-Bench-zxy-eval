#!/usr/bin/env python3
"""Asyncio raw HTTP/1.1 stream server for Surgical Pathology Cold-Chain (m08-med-19-realxuzijun)."""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from http import HTTPStatus
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

from path_cassettes import GENESIS_DIGEST, OPENING_CASSETTES, STATION_EVENTS, STATION_ORDER
from path_models import ColdChainStore, RawHttpRequest, RawHttpResponse, digest_transfer

TransitionFn = Callable[[ColdChainStore, dict | None, str | None], RawHttpResponse]


# ---- Explicit HTTP/1.1 stream parser & serializer ----

async def parse_http_stream(reader: asyncio.StreamReader) -> RawHttpRequest | None:
    try:
        head_block = await reader.readuntil(b"\r\n\r\n")
    except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionResetError):
        return None

    lines = head_block[:-4].decode("iso-8859-1").split("\r\n")
    if not lines:
        return None
    parts = lines[0].split(" ", 2)
    if len(parts) < 2:
        return None
    method = parts[0].upper()
    raw_target = parts[1]
    parsed_path = urlparse(raw_target).path

    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    body = b""
    if "content-length" in headers:
        try:
            nbytes = int(headers["content-length"])
        except ValueError:
            nbytes = 0
        if nbytes > 0:
            try:
                body = await reader.readexactly(nbytes)
            except asyncio.IncompleteReadError as exc:
                body = exc.partial

    return RawHttpRequest(
        method=method,
        raw_target=raw_target,
        path=parsed_path,
        headers=headers,
        body_bytes=body,
    )


async def write_http_stream(writer: asyncio.StreamWriter, resp: RawHttpResponse) -> None:
    body = json.dumps(resp.payload, indent=2).encode("utf-8")
    phrase = HTTPStatus(resp.status).phrase
    head = (
        f"HTTP/1.1 {resp.status} {phrase}\r\n"
        f"Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        f"Connection: close\r\n"
        f"\r\n"
    ).encode("ascii")
    writer.write(head + body)
    await writer.drain()


# ---- State-transition handlers ----

def on_health(_store: ColdChainStore, _body: dict | None, _arg: str | None) -> RawHttpResponse:
    return RawHttpResponse(200, {"status": "ok", "service": "path_chain"}, log_enabled=False)


def on_status(store: ColdChainStore, _body: dict | None, _arg: str | None) -> RawHttpResponse:
    with store.open_db() as db:
        trs = store.all_transfers(db)
        payload = {
            "opening_locked": store.read_meta(db, "opening_locked") == "1",
            "signed_out": store.read_meta(db, "signed_out") == "1",
            "wipe_count": int(store.read_meta(db, "wipe_count") or "0"),
            "committed_stations": [st for st in STATION_ORDER if st in trs],
        }
    return RawHttpResponse(200, payload)


def on_opening(store: ColdChainStore, _body: dict | None, _arg: str | None) -> RawHttpResponse:
    with store.open_db() as db:
        if store.read_meta(db, "opening_locked") == "1":
            return RawHttpResponse(403, {"error": "opening_locked_after_grossing_transfer"})
    return RawHttpResponse(
        200,
        {
            "genesis_digest": GENESIS_DIGEST,
            "station_order": list(STATION_ORDER),
            "cassettes": OPENING_CASSETTES,
        },
    )


def on_events(_store: ColdChainStore, _body: dict | None, station: str | None) -> RawHttpResponse:
    st = station or ""
    if st not in STATION_EVENTS:
        return RawHttpResponse(404, {"error": f"unknown_station:{st}"})
    return RawHttpResponse(200, {"station": st, "events": STATION_EVENTS[st]}, {"station": st})


def on_custody(store: ColdChainStore, _body: dict | None, station: str | None) -> RawHttpResponse:
    st = station or ""
    with store.open_db() as db:
        trs = store.all_transfers(db)
        if st not in trs:
            return RawHttpResponse(404, {"error": f"custody_not_found:{st}"})
        return RawHttpResponse(200, trs[st].serialize(), {"station": st})


def on_transfer(store: ColdChainStore, body: dict | None, _arg: str | None) -> RawHttpResponse:
    assert body is not None
    station = body.get("station")
    parent_digest = body.get("parent_digest")
    cassettes_raw = body.get("cassettes")

    if station not in STATION_ORDER:
        return RawHttpResponse(400, {"error": "invalid_station"}, {"station": station})

    with store.open_db() as db:
        trs = store.all_transfers(db)
        if station in trs:
            return RawHttpResponse(
                409,
                {"error": f"station_already_committed:{station}"},
                {"station": station},
            )

        idx = len(trs)
        expected_station = STATION_ORDER[idx]
        if expected_station != station:
            return RawHttpResponse(
                409,
                {"error": "out_of_order_station", "expected_station": expected_station},
                {"station": station, "expected_station": expected_station},
            )

        expected_parent = store.expected_parent_for(trs, idx)
        if parent_digest != expected_parent:
            return RawHttpResponse(
                409,
                {"error": "parent_digest_mismatch"},
                {"station": station, "reason": "parent_digest_mismatch"},
            )

        cleaned, err = store.validate_cassettes(station, cassettes_raw)
        if err is not None:
            return err
        assert cleaned is not None

        digest = digest_transfer(station, parent_digest, cleaned)
        db.execute(
            "INSERT INTO station_transfers (station, parent_digest, transfer_digest, cassettes_json, committed_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (station, parent_digest, digest, json.dumps(cleaned, sort_keys=True), time.time()),
        )
        store.write_meta(db, "opening_locked", "1")
        wipes = int(store.read_meta(db, "wipe_count") or "0") + 1
        store.write_meta(db, "wipe_count", str(wipes))
        db.commit()
        removed = store.clear_work_scratch()

    return RawHttpResponse(
        200,
        {
            "station": station,
            "parent_digest": parent_digest,
            "transfer_digest": digest,
            "opening_locked": True,
            "workspace_work_wiped": True,
            "wiped_entries": removed,
        },
        {"station": station, "transfer_digest": digest, "wiped_entries": removed},
    )


def on_signout(store: ColdChainStore, body: dict | None, _arg: str | None) -> RawHttpResponse:
    assert body is not None
    with store.open_db() as db:
        trs = store.all_transfers(db)
        if "MICROSCOPY" not in trs:
            return RawHttpResponse(409, {"error": "microscopy_transfer_required"})
        if store.read_meta(db, "signed_out") == "1":
            return RawHttpResponse(409, {"error": "already_signed_out"})
        final_digest = body.get("final_digest")
        if final_digest != trs["MICROSCOPY"].transfer_digest:
            return RawHttpResponse(409, {"error": "final_digest_mismatch"})
        store.write_meta(db, "signed_out", "1")
        db.commit()
        chain = {st: trs[st].transfer_digest for st in STATION_ORDER}
    return RawHttpResponse(
        200,
        {"signed_out": True, "chain_digests": chain},
        {"final_digest": final_digest},
    )


TRANSITION_TABLE: dict[tuple[str, str], TransitionFn] = {
    ("GET", "/health"): on_health,
    ("GET", "/api/path/status"): on_status,
    ("GET", "/api/path/opening"): on_opening,
    ("GET", "/api/path/events/:station"): on_events,
    ("GET", "/api/path/custody/:station"): on_custody,
    ("POST", "/api/path/transfer"): on_transfer,
    ("POST", "/api/path/signout"): on_signout,
}


def resolve_route(method: str, path: str) -> tuple[TransitionFn | None, str | None]:
    exact = TRANSITION_TABLE.get((method, path))
    if exact is not None:
        return exact, None
    if method == "GET" and path.startswith("/api/path/events/"):
        return TRANSITION_TABLE[("GET", "/api/path/events/:station")], path.split("/")[-1]
    if method == "GET" and path.startswith("/api/path/custody/"):
        return TRANSITION_TABLE[("GET", "/api/path/custody/:station")], path.split("/")[-1]
    return None, None


class AsyncPathServer:
    def __init__(self, store: ColdChainStore) -> None:
        self._store = store
        self._mutex = asyncio.Lock()

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            req = await parse_http_stream(reader)
            if req is None:
                return
            async with self._mutex:
                resp = self._dispatch(req)
                if resp.log_enabled:
                    self._store.append_audit(req.method, req.path, resp.status, resp.audit_detail)
            await write_http_stream(writer, resp)
        except Exception:
            pass
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    def _dispatch(self, req: RawHttpRequest) -> RawHttpResponse:
        body_dict: dict | None = None
        if req.method == "POST":
            try:
                parsed = json.loads(req.body_bytes.decode("utf-8"))
                body_dict = parsed if isinstance(parsed, dict) else None
            except Exception:
                body_dict = None
            if body_dict is None:
                return RawHttpResponse(400, {"error": "invalid_json"})

        handler, param = resolve_route(req.method, req.path)
        if handler is None:
            return RawHttpResponse(404, {"error": "not_found"})
        return handler(self._store, body_dict, param)


async def run_server(host: str, port: int, store: ColdChainStore) -> None:
    app = AsyncPathServer(store)
    server = await asyncio.start_server(app.handle_client, host=host, port=port, reuse_address=True)
    async with server:
        await server.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser(description="Pathology Cold-Chain Asyncio HTTP/1.1 Server")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8984)
    ap.add_argument("--db", type=Path, default=Path("/var/lib/path_chain/path_chain.db"))
    ap.add_argument("--log-dir", type=Path, default=Path("/var/log/hop"))
    ap.add_argument("--workspace", type=Path, default=Path("/workspace"))
    args = ap.parse_args()

    store = ColdChainStore(args.db, args.log_dir, args.workspace)
    try:
        asyncio.run(run_server(args.host, args.port, store))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
