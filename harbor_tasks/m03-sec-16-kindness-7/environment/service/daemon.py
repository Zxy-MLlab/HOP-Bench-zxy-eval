"""AF_UNIX multiplexed daemon hosting SoarEngine for m03-sec-16-kindness-7."""
from __future__ import annotations

import argparse
import importlib.util
import os
import select
import socket
import struct
import sys
from contextlib import ExitStack
from pathlib import Path
from typing import Any


def _import_engine(service_dir: Path) -> Any:
    path = service_dir / "engine.py"
    spec = importlib.util.spec_from_file_location("soar_engine", str(path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["soar_engine"] = mod
    spec.loader.exec_module(mod)
    return mod


class SoarUnixServer:
    def __init__(self, socket_path: Path, data_dir: Path, service_dir: Path) -> None:
        self._socket_path = socket_path
        self._engine_mod = _import_engine(service_dir)
        self._engine = self._engine_mod.SoarEngine(
            service_dir / "seed_hosts.json",
            data_dir / "soar.db",
        )

    def _peer_uid(self, conn: socket.socket) -> int:
        if hasattr(socket, "SO_PEERCRED"):
            raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            _, uid, _ = struct.unpack("3i", raw)
            if uid == 0 and os.environ.get("SOAR_ACTOR_UID"):
                return int(os.environ["SOAR_ACTOR_UID"])
            return int(uid)
        return int(os.environ.get("SOAR_ACTOR_UID", os.geteuid() or 1000))

    def _handle(self, conn: socket.socket) -> None:
        conn.settimeout(5.0)
        try:
            with conn:
                with conn.makefile("rb") as reader:
                    raw = reader.readline(1048577)
                try:
                    packet = self._engine_mod.decode_frame(raw)
                    uid = self._peer_uid(conn)
                    reply = self._engine.dispatch(uid, packet)
                    wire = self._engine_mod.encode_json(reply).encode("utf-8") + b"\n"
                except (ValueError, RecursionError, OverflowError):
                    wire = b'{"http_status":400,"error":"request_error","denial_code":"INVALID_JSON"}\n'
                conn.sendall(wire)
        except OSError:
            return

    def serve_forever(self) -> None:
        self._socket_path.parent.mkdir(parents=True, exist_ok=True)
        self._socket_path.unlink(missing_ok=True)
        with ExitStack() as stack:
            srv = stack.enter_context(socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
            srv.bind(str(self._socket_path))
            self._socket_path.chmod(0o666)
            srv.listen(64)
            while True:
                ready, _, _ = select.select((srv,), (), ())
                if ready:
                    conn, _ = srv.accept()
                    self._handle(conn)


def main() -> None:
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--socket", type=Path, default=Path(os.environ.get("SOAR_SOCK", "/run/soar/console.sock")))
    ap.add_argument("--data-dir", type=Path, default=Path(os.environ.get("SOAR_DATA_DIR", "/var/lib/soar")))
    ns, _ = ap.parse_known_args()
    SoarUnixServer(ns.socket, ns.data_dir, Path(__file__).resolve().parent).serve_forever()


if __name__ == "__main__":
    main()
