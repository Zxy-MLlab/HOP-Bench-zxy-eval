"""Locked threaded AF_UNIX daemon for m07-sec-11-lh authority register."""
from __future__ import annotations

import os
import socket
import socketserver
import struct
import sys
import threading
from pathlib import Path

SERVICE_PATH = Path(__file__).resolve().parent
if str(SERVICE_PATH) not in sys.path:
    sys.path.insert(0, str(SERVICE_PATH))

from authority_uow import (  # noqa: E402
    AuthorityRegisterEngine,
    decode_packet_bytes,
    serialize_canonical,
)

BAD_WIRE = b'{"error":"invalid JSON packet"}\n'


class LockedAuthorityServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, sock_path: Path, engine: AuthorityRegisterEngine) -> None:
        self.engine = engine
        self.tx_lock = threading.RLock()
        sock_path.parent.mkdir(parents=True, exist_ok=True)
        sock_path.unlink(missing_ok=True)
        super().__init__(str(sock_path), AuthorityClientHandler)
        sock_path.chmod(0o666)


class AuthorityClientHandler(socketserver.StreamRequestHandler):
    @staticmethod
    def _client_uid(sock: socket.socket) -> int:
        env_override = os.environ.get("RECORDS_ACTOR_UID")
        if env_override is not None:
            return int(env_override)
        if hasattr(socket, "SO_PEERCRED"):
            cred = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            return int(struct.unpack("3i", cred)[1])
        return os.geteuid()

    def handle(self) -> None:
        self.request.settimeout(5.0)
        try:
            raw = self.rfile.readline(1048577)
            packet = decode_packet_bytes(raw)
            uid = self._client_uid(self.request)
            with self.server.tx_lock:  # type: ignore[attr-defined]
                reply = self.server.engine.dispatch(uid, packet)  # type: ignore[attr-defined]
            self.wfile.write(serialize_canonical(reply).encode("utf-8") + b"\n")
        except (ValueError, RecursionError, OverflowError):
            self.wfile.write(BAD_WIRE)
        except OSError:
            pass


def main() -> None:
    data_dir = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
    sock_path = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
    run_root = Path(os.environ.get("RECORDS_RUN_ROOT", "/run"))
    group_file = Path(os.environ.get("RECORDS_GROUP_FILE", "/run/records/group"))
    engine = AuthorityRegisterEngine(SERVICE_PATH, data_dir, run_root, group_file)
    with LockedAuthorityServer(sock_path, engine) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
