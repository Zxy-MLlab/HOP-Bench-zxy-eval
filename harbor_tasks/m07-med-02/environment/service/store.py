"""AF_UNIX packet server for m07-med-02 claims settlement state machine."""
from __future__ import annotations

import socket
import socketserver
import struct
import sys
from pathlib import Path

SERVICE_ROOT = Path(__file__).resolve().parent
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from claims_engine import ClaimsStateMachine, canonical_dump, strict_parse_line  # noqa: E402

SOCKET_PATH = Path("/run/records/office.sock")
STORE_DIR = Path("/var/lib/records")
WIRE_ERR = b'{"error":"invalid JSON packet"}\n'


class ClaimsUnixServer(socketserver.UnixStreamServer):
    def __init__(self, sock_path: Path, machine: ClaimsStateMachine) -> None:
        self.machine = machine
        sock_path.unlink(missing_ok=True)
        super().__init__(str(sock_path), ClaimsSocketHandler)
        sock_path.chmod(0o666)


class ClaimsSocketHandler(socketserver.BaseRequestHandler):
    def _recv_line(self) -> bytes:
        chunks = bytearray()
        while len(chunks) <= 1048576:
            piece = self.request.recv(65536)
            if not piece:
                break
            idx = piece.find(b"\n")
            if idx != -1:
                chunks.extend(piece[: idx + 1])
                break
            chunks.extend(piece)
        return bytes(chunks)

    def handle(self) -> None:
        self.request.settimeout(5.0)
        try:
            frame = self._recv_line()
            packet = strict_parse_line(frame)
            cred = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            uid = int(struct.unpack("3i", cred)[1])
            reply = self.server.machine.step(uid, packet)  # type: ignore[attr-defined]
            self.request.sendall(canonical_dump(reply).encode("utf-8") + b"\n")
        except (ValueError, RecursionError, OverflowError):
            try:
                self.request.sendall(WIRE_ERR)
            except OSError:
                pass
        except OSError:
            pass


def main() -> None:
    machine = ClaimsStateMachine.from_paths(SERVICE_ROOT, STORE_DIR)
    with ClaimsUnixServer(SOCKET_PATH, machine) as srv:
        srv.serve_forever()


if __name__ == "__main__":
    main()
