"""Selectors-driven Unix socket daemon for m03-med-13-fyzev."""
from __future__ import annotations

import importlib.util
import json
import os
import selectors
import socket
import struct
import sys
from pathlib import Path
from typing import Any


def _import_pipeline(service_dir: Path) -> Any:
    target = service_dir / "seal_pipeline.py"
    spec = importlib.util.spec_from_file_location("seal_pipeline", str(target))
    if spec is None or spec.loader is None:
        raise ImportError(f"missing {target}")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["seal_pipeline"] = mod
    spec.loader.exec_module(mod)
    return mod


def _peer_uid(sock: socket.socket) -> int:
    if hasattr(socket, "SO_PEERCRED"):
        uid = int(struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1])
        if uid == 0 and os.environ.get("RECORDS_ACTOR_UID"):
            return int(os.environ["RECORDS_ACTOR_UID"])
        return uid
    return int(os.environ.get("RECORDS_ACTOR_UID", os.geteuid() or 1000))


def _serve_client(client: socket.socket, conn: Any, cfg: Any, pipe: Any) -> None:
    client.settimeout(5.0)
    try:
        with client:
            with client.makefile("rb") as reader:
                raw = reader.readline(1048577)
            try:
                packet = pipe.decode_packet_line(raw)
                result = pipe.execute_packet(conn, cfg, _peer_uid(client), packet)
                response = pipe.canonical_json(result).encode("utf-8") + b"\n"
            except (ValueError, RecursionError, OverflowError):
                response = b'{"error":"invalid JSON packet"}\n'
            client.sendall(response)
    except OSError:
        return


def run_daemon() -> None:
    service_dir = Path(__file__).resolve().parent
    pipe = _import_pipeline(service_dir)
    data_dir = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
    sock_path = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
    archive_dir = Path(os.environ.get("RECORDS_ARCHIVE_DIR", "/workspace/archive"))
    run_dir = Path(os.environ.get("RECORDS_RUN_DIR", "/run"))

    cfg = pipe.SealConfig(
        policy=json.loads((service_dir / "policy.json").read_text()),
        inbox=json.loads((service_dir / "incoming.json").read_text()),
        archive_dir=archive_dir,
        run_dir=run_dir,
    )
    db_conn = pipe.init_database(data_dir / "office.db")

    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)
    selector = selectors.DefaultSelector()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(sock_path))
        sock_path.chmod(0o666)
        listener.listen(64)
        selector.register(listener, selectors.EVENT_READ)
        while True:
            for key, _ in selector.select():
                accepted, _ = key.fileobj.accept()
                _serve_client(accepted, db_conn, cfg, pipe)
    finally:
        selector.close()
        listener.close()
        db_conn.close()


if __name__ == "__main__":
    run_daemon()
