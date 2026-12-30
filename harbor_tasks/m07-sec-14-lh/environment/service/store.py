"""Selector-backed command gateway for m07-sec-14-lh roaming clearing register."""
from __future__ import annotations

import functools
import os
import selectors
import socket
import struct
import sys
from pathlib import Path
from typing import Callable

_SERVICE_HOME = Path(__file__).resolve().parent
sys.path.insert(0, str(_SERVICE_HOME))

import roaming_store_ops as ops  # noqa: E402


class SelectorCommandGateway:
    """Event-loop Unix domain socket gateway binding accepted sockets to RoamingCommandBus."""

    SOCKET_PATH = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
    DATA_ROOT = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
    RUN_ROOT = Path(os.environ.get("RECORDS_RUN_ROOT", "/run"))
    BAD_PACKET_BYTES = b'{"error":"invalid JSON packet"}\n'

    def __init__(self, bus: ops.RoamingCommandBus) -> None:
        self._bus = bus
        self._selector = selectors.DefaultSelector()

    def _handle_accept(self, listener: socket.socket) -> None:
        try:
            peer, _ = listener.accept()
        except BlockingIOError:
            return
        peer.settimeout(5.0)
        try:
            with peer:
                raw = peer.makefile("rb").readline(1048577)
                try:
                    decoded = ops.decode_strict_frame(raw)
                    if os.environ.get("RECORDS_ACTOR_UID") is not None:
                        actor_uid = int(os.environ["RECORDS_ACTOR_UID"])
                    elif hasattr(socket, "SO_PEERCRED"):
                        cred = peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                        actor_uid = int(struct.unpack("3i", cred)[1])
                    else:
                        actor_uid = os.geteuid()
                    payload = self._bus.dispatch(actor_uid, decoded)
                    encoded = ops.encode_wire_json(payload).encode("utf-8") + b"\n"
                except (ValueError, RecursionError, OverflowError):
                    encoded = self.BAD_PACKET_BYTES
                peer.sendall(encoded)
        except OSError:
            return

    def run_forever(self) -> None:
        self.SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
        self.SOCKET_PATH.unlink(missing_ok=True)
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        listener.bind(str(self.SOCKET_PATH))
        self.SOCKET_PATH.chmod(0o666)
        listener.listen(64)
        listener.setblocking(False)
        callback: Callable[[], None] = functools.partial(self._handle_accept, listener)
        self._selector.register(listener, selectors.EVENT_READ, data=callback)
        try:
            while True:
                for key, _ in self._selector.select():
                    key.data()
        finally:
            self._selector.close()
            listener.close()


if __name__ == "__main__":
    gateway = SelectorCommandGateway(
        ops.RoamingCommandBus.open_service(
            _SERVICE_HOME,
            SelectorCommandGateway.DATA_ROOT,
            SelectorCommandGateway.RUN_ROOT,
        )
    )
    gateway.run_forever()
