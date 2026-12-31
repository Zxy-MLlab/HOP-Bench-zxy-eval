"""Dataclass-configured AF_UNIX daemon for m03-sec-16-kindness-7 witness ledger."""
from __future__ import annotations

import argparse
import importlib.util
import os
import select
import socket
import struct
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class DaemonConfig:
    socket_path: Path = Path("/run/records/office.sock")
    data_dir: Path = Path("/var/lib/records")
    run_root: Path = Path("/run")
    service_dir: Path = Path(__file__).resolve().parent
    client_timeout_sec: float = 5.0
    max_frame_bytes: int = 1048576
    backlog: int = 64


def _load_witness_ops(service_dir: Path) -> Any:
    module_path = service_dir / "witness_ops.py"
    spec = importlib.util.spec_from_file_location("witness_ops", str(module_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["witness_ops"] = module
    spec.loader.exec_module(module)
    return module


class WitnessUnixDaemon:
    """Multiplexed select() daemon bridging AF_UNIX clients to WitnessLedgerService."""

    def __init__(self, cfg: DaemonConfig) -> None:
        self._cfg = cfg
        self._ops = _load_witness_ops(cfg.service_dir)
        self._service = self._ops.WitnessLedgerService.open(cfg.service_dir, cfg.data_dir, cfg.run_root)

    def _peer_uid(self, sock: socket.socket) -> int:
        if hasattr(socket, "SO_PEERCRED"):
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            _, uid, _ = struct.unpack("3i", raw)
            if uid == 0 and os.environ.get("RECORDS_ACTOR_UID"):
                return int(os.environ["RECORDS_ACTOR_UID"])
            return int(uid)
        return int(os.environ.get("RECORDS_ACTOR_UID", os.geteuid() or 1000))

    def _process_socket(self, client: socket.socket) -> None:
        client.settimeout(self._cfg.client_timeout_sec)
        try:
            with client:
                with client.makefile("rb") as reader:
                    raw_line = reader.readline(self._cfg.max_frame_bytes + 1)
                try:
                    packet = self._ops.parse_wire_packet(raw_line)
                    uid = self._peer_uid(client)
                    reply = self._service.execute(uid, packet)
                    wire = self._ops.dump_strict_json(reply).encode("utf-8") + b"\n"
                except (ValueError, RecursionError, OverflowError):
                    wire = b'{"error":"invalid JSON packet"}\n'
                client.sendall(wire)
        except OSError:
            return

    def serve(self) -> None:
        self._cfg.socket_path.parent.mkdir(parents=True, exist_ok=True)
        self._cfg.socket_path.unlink(missing_ok=True)
        with ExitStack() as stack:
            srv = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            srv.bind(str(self._cfg.socket_path))
            self._cfg.socket_path.chmod(0o666)
            srv.listen(self._cfg.backlog)
            while True:
                ready, _, _ = select.select((srv,), (), ())
                if ready:
                    conn, _ = srv.accept()
                    self._process_socket(conn)


def _parse_args() -> DaemonConfig:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument(
        "--socket",
        type=Path,
        default=Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock")),
    )
    ap.add_argument(
        "--data-dir",
        type=Path,
        default=Path(os.environ.get("RECORDS_DIR", "/var/lib/records")),
    )
    ns, _ = ap.parse_known_args()
    run_root = Path(os.environ.get("RECORDS_RUN_DIR", "/run"))
    return DaemonConfig(socket_path=ns.socket, data_dir=ns.data_dir, run_root=run_root)


if __name__ == "__main__":
    WitnessUnixDaemon(_parse_args()).serve()
