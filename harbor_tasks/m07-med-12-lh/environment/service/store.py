"""Unix-domain socket frontend for m07-med-12-lh genomics release register."""
from __future__ import annotations

import os
import socket
import struct
import sys
from contextlib import closing
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent
if str(SERVICE_DIR) not in sys.path:
    sys.path.insert(0, str(SERVICE_DIR))

from genomics_repo import GenomicsRepository, WireJsonCodec  # noqa: E402

SOCKET_LOCATION = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
DATA_LOCATION = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
RUN_ROOT = Path(os.environ.get("RECORDS_RUN_ROOT", "/run"))
INVALID_FRAME_REPLY = b'{"error":"invalid JSON packet"}\n'


class GenomicsUnixEndpoint:
    """Sequential AF_UNIX line-framed server delegating transactions to GenomicsRepository."""

    def __init__(self, repo: GenomicsRepository, sock_path: Path = SOCKET_LOCATION) -> None:
        self._repo = repo
        self._sock_path = sock_path

    @staticmethod
    def _peer_uid(conn: socket.socket) -> int:
        if os.environ.get("RECORDS_ACTOR_UID") is not None:
            return int(os.environ["RECORDS_ACTOR_UID"])
        if hasattr(socket, "SO_PEERCRED"):
            creds = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            _, uid, _ = struct.unpack("3i", creds)
            return int(uid)
        return os.geteuid()

    def _serve_client(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        with closing(conn):
            reader = conn.makefile("rb")
            writer = conn.makefile("wb")
            try:
                raw_line = reader.readline(1048577)
                packet = WireJsonCodec.parse_frame(raw_line)
                uid = self._peer_uid(conn)
                response = self._repo.process_packet(uid, packet)
                writer.write(WireJsonCodec.dump_canonical(response).encode("utf-8") + b"\n")
                writer.flush()
            except (ValueError, RecursionError, OverflowError):
                writer.write(INVALID_FRAME_REPLY)
                writer.flush()
            except OSError:
                pass
            finally:
                reader.close()
                writer.close()

    def serve_forever(self) -> None:
        self._sock_path.parent.mkdir(parents=True, exist_ok=True)
        self._sock_path.unlink(missing_ok=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(self._sock_path))
            self._sock_path.chmod(0o666)
            listener.listen(64)
            while True:
                client_sock, _ = listener.accept()
                self._serve_client(client_sock)


def build_repository(
    service_dir: Path = SERVICE_DIR,
    data_dir: Path = DATA_LOCATION,
    run_root: Path = RUN_ROOT,
) -> GenomicsRepository:
    return GenomicsRepository.from_directories(service_dir, data_dir, run_root)


def main() -> None:
    repo = build_repository()
    GenomicsUnixEndpoint(repo).serve_forever()


if __name__ == "__main__":
    main()
