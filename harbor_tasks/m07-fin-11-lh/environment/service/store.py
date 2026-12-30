"""AF_UNIX daemon entrypoint for m07-fin-11-lh prime-broker margin register."""
from __future__ import annotations

import os
import socket
import struct
import sys
from contextlib import ExitStack
from pathlib import Path

SERVICE_HOME = Path(__file__).resolve().parent
if str(SERVICE_HOME) not in sys.path:
    sys.path.insert(0, str(SERVICE_HOME))

from margin_ledger import (  # noqa: E402
    LedgerPaths,
    MarginRegisterService,
    decode_wire_frame,
    to_canonical_json,
)

INVALID_WIRE = b'{"error":"invalid JSON packet"}\n'


def resolve_peer_uid(conn: socket.socket) -> int:
    override = os.environ.get("RECORDS_ACTOR_UID")
    if override is not None:
        return int(override)
    if hasattr(socket, "SO_PEERCRED"):
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        return int(struct.unpack("3i", raw)[1])
    return os.geteuid()


def serve_connection(conn: socket.socket, service: MarginRegisterService) -> None:
    conn.settimeout(5.0)
    with ExitStack() as stack:
        stack.enter_context(conn)
        rfile = stack.enter_context(conn.makefile("rb"))
        wfile = stack.enter_context(conn.makefile("wb"))
        try:
            frame = rfile.readline(1048577)
            packet = decode_wire_frame(frame)
            uid = resolve_peer_uid(conn)
            reply = service.handle_packet(uid, packet)
            wfile.write(to_canonical_json(reply).encode("utf-8") + b"\n")
            wfile.flush()
        except (ValueError, RecursionError, OverflowError):
            wfile.write(INVALID_WIRE)
            wfile.flush()
        except OSError:
            pass


def run_daemon() -> None:
    sock_path = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
    paths = LedgerPaths(
        service_dir=SERVICE_HOME,
        data_dir=Path(os.environ.get("RECORDS_DIR", "/var/lib/records")),
        run_root=Path(os.environ.get("RECORDS_RUN_ROOT", "/run")),
    )
    service = MarginRegisterService(paths)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
        srv.bind(str(sock_path))
        sock_path.chmod(0o666)
        srv.listen(32)
        while True:
            client, _ = srv.accept()
            serve_connection(client, service)


if __name__ == "__main__":
    run_daemon()
