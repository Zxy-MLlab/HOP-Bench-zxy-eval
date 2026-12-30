"""Single-worker executor AF_UNIX server for m07-sec-16-kindness-7 zone register."""
from __future__ import annotations

import os
import socket
import struct
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from zone_kernel import CanonicalCodec, ZoneKernel  # noqa: E402

BAD_JSON_LINE = b'{"error":"invalid JSON packet"}\n'


def peer_uid(conn: socket.socket) -> int:
    override = os.environ.get("RECORDS_ACTOR_UID")
    if override is not None:
        return int(override)
    if hasattr(socket, "SO_PEERCRED"):
        raw = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        return int(struct.unpack("3i", raw)[1])
    return os.geteuid()


def process_client(conn: socket.socket, kernel: ZoneKernel, pool: ThreadPoolExecutor) -> None:
    conn.settimeout(5.0)
    try:
        with conn:
            raw = conn.makefile("rb").readline(1048577)
            try:
                packet = CanonicalCodec.decode_frame(raw)
                uid = peer_uid(conn)
                future = pool.submit(kernel.transact, uid, packet)
                reply = future.result(timeout=10.0)
                payload = CanonicalCodec.encode(reply).encode("utf-8") + b"\n"
            except (ValueError, RecursionError, OverflowError):
                payload = BAD_JSON_LINE
            conn.sendall(payload)
    except OSError:
        return


def main() -> None:
    data_dir = Path(os.environ.get("RECORDS_DIR", "/var/lib/records"))
    sock_path = Path(os.environ.get("RECORDS_SOCK", "/run/records/office.sock"))
    run_root = Path(os.environ.get("RECORDS_RUN_ROOT", "/run"))
    group_file = Path(os.environ.get("RECORDS_GROUP_FILE", "/run/records/group"))

    kernel = ZoneKernel(ROOT, data_dir, run_root, group_file)
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    sock_path.unlink(missing_ok=True)

    with ThreadPoolExecutor(max_workers=1) as pool, socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
        srv.bind(str(sock_path))
        sock_path.chmod(0o666)
        srv.listen(64)
        while True:
            client, _ = srv.accept()
            process_client(client, kernel, pool)


if __name__ == "__main__":
    main()
