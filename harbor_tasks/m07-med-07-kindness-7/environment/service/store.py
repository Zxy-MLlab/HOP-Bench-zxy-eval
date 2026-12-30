"""Asyncio AF_UNIX server hosting the m07-med-07-kindness-7 custody pipeline."""
from __future__ import annotations

import asyncio
import os
import socket
import struct
import sys
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from custody_state import (  # noqa: E402
    build_pipeline,
    open_custody_env,
    parse_packet_line,
    serialize_json,
)

SOCK_PATH = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
DATA_DIR = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
RUN_ROOT = Path(os.environ.get("RECORDS_RUN_ROOT", "/run"))
BAD_PACKET_WIRE = b'{"error":"invalid JSON packet"}\n'


def _peer_uid_from_writer(writer: asyncio.StreamWriter) -> int:
    if os.environ.get("RECORDS_ACTOR_UID") is not None:
        return int(os.environ["RECORDS_ACTOR_UID"])
    if hasattr(socket, "SO_PEERCRED"):
        sock = writer.get_extra_info("socket")
        cred = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        return int(struct.unpack("3i", cred)[1])
    return os.geteuid()


async def _read_bounded_line(reader: asyncio.StreamReader, limit: int = 1048577) -> bytes:
    buf = bytearray()
    while len(buf) < limit:
        chunk = await reader.read(min(65536, limit - len(buf)))
        if not chunk:
            break
        nl = chunk.find(b"\n")
        if nl != -1:
            buf.extend(chunk[: nl + 1])
            break
        buf.extend(chunk)
    return bytes(buf)


def _make_client_callback(
    dispatch: Callable[[int, Any], dict[str, Any]],
) -> Callable[[asyncio.StreamReader, asyncio.StreamWriter], Any]:
    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await asyncio.wait_for(_read_bounded_line(reader), timeout=5.0)
            packet = parse_packet_line(raw)
            uid = _peer_uid_from_writer(writer)
            reply = dispatch(uid, packet)
            writer.write(serialize_json(reply).encode("utf-8") + b"\n")
            await writer.drain()
        except (ValueError, RecursionError, OverflowError):
            try:
                writer.write(BAD_PACKET_WIRE)
                await writer.drain()
            except OSError:
                pass
        except (asyncio.TimeoutError, OSError):
            pass
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    return on_client


async def serve_async(sock_path: Path = SOCK_PATH) -> None:
    env = open_custody_env(HERE, DATA_DIR, RUN_ROOT)
    dispatch = build_pipeline(env)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)
    server = await asyncio.start_unix_server(_make_client_callback(dispatch), path=str(sock_path))
    sock_path.chmod(0o666)
    async with server:
        await server.serve_forever()


def main() -> None:
    asyncio.run(serve_async())


if __name__ == "__main__":
    main()
