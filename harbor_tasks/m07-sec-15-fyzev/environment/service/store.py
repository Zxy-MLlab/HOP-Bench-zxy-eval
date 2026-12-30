"""Select-loop AF_UNIX daemon for m07-sec-15-fyzev wave replica register."""
from __future__ import annotations

import os
import select
import socket
import struct
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from wave_projector import WavePolicyLedger, decode_json_line, encode_json  # noqa: E402

ERROR_REPLY = b'{"error":"invalid JSON packet"}\n'


def _peer_uid(sock: socket.socket) -> int:
    override = os.environ.get("RECORDS_ACTOR_UID")
    if override is not None:
        return int(override)
    if hasattr(socket, "SO_PEERCRED"):
        cred = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        return int(struct.unpack("3i", cred)[1])
    return os.geteuid()


def _handle_peer(peer: socket.socket, ledger: WavePolicyLedger) -> None:
    peer.settimeout(5.0)
    try:
        with peer:
            raw = peer.makefile("rb").readline(1048577)
            try:
                packet = decode_json_line(raw)
                uid = _peer_uid(peer)
                reply = ledger.apply(uid, packet)
                wire = encode_json(reply).encode("utf-8") + b"\n"
            except (ValueError, RecursionError, OverflowError):
                wire = ERROR_REPLY
            peer.sendall(wire)
    except OSError:
        return


def serve() -> None:
    data_dir = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
    sock_path = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
    run_root = Path(os.environ.get("RECORDS_RUN_ROOT", "/run"))
    group_file = Path(os.environ.get("RECORDS_GROUP_FILE", "/run/records/group"))

    ledger = WavePolicyLedger(HERE, data_dir, run_root, group_file)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)

    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(sock_path))
        sock_path.chmod(0o666)
        listener.listen(64)
        listener.setblocking(False)
        while True:
            readable, _, _ = select.select([listener], [], [], 1.0)
            if not readable:
                continue
            try:
                conn, _ = listener.accept()
            except BlockingIOError:
                continue
            _handle_peer(conn, ledger)
    finally:
        listener.close()


if __name__ == "__main__":
    serve()
