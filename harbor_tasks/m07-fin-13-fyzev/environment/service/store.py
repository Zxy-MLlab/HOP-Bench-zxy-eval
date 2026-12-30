"""Unix socket entrypoint for m07-fin-13-fyzev sealed audit register."""
from __future__ import annotations

import io
import os
import socket
import socketserver
import struct
import sys
from pathlib import Path
from typing import Any, Callable

SERVICE_DIR = Path(__file__).resolve().parent
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from seal_register import (  # noqa: E402
    build_register_handler,
    dump_strict_json,
    parse_line_packet,
)

ERR_JSON = b'{"error":"invalid JSON packet"}\n'


def _extract_uid(sock: socket.socket) -> int:
    env_uid = os.environ.get("RECORDS_ACTOR_UID")
    if env_uid is not None:
        return int(env_uid)
    if hasattr(socket, "SO_PEERCRED"):
        cred = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        return int(struct.unpack("3i", cred)[1])
    return os.geteuid()


class SealRequestHandler(socketserver.BaseRequestHandler):
    def _read_frame(self) -> bytes:
        buf = io.BytesIO()
        while buf.tell() <= 1048576:
            chunk = self.request.recv(32768)
            if not chunk:
                break
            nl = chunk.find(b"\n")
            if nl >= 0:
                buf.write(chunk[: nl + 1])
                break
            buf.write(chunk)
        return buf.getvalue()

    def handle(self) -> None:
        self.request.settimeout(5.0)
        try:
            packet = parse_line_packet(self._read_frame())
            uid = _extract_uid(self.request)
            result = self.server.dispatch_fn(uid, packet)  # type: ignore[attr-defined]
            self.request.sendall(dump_strict_json(result).encode("utf-8") + b"\n")
        except (ValueError, RecursionError, OverflowError):
            try:
                self.request.sendall(ERR_JSON)
            except OSError:
                pass
        except OSError:
            pass


class SealUnixServer(socketserver.UnixStreamServer):
    def __init__(self, sock_path: Path, dispatch_fn: Callable[[int, Any], dict[str, Any]]) -> None:
        self.dispatch_fn = dispatch_fn
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        sock_path.unlink(missing_ok=True)
        super().__init__(str(sock_path), SealRequestHandler)
        sock_path.chmod(0o666)


def main() -> None:
    data_dir = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
    sock_path = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
    run_root = Path(os.environ.get("RECORDS_RUN_ROOT", "/run"))
    archive_dir = Path(os.environ.get("RECORDS_ARCHIVE_DIR", "/workspace/archive"))
    handler = build_register_handler(SERVICE_DIR, data_dir, run_root, archive_dir)
    with SealUnixServer(sock_path, handler) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
