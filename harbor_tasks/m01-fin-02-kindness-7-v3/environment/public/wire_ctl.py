#!/usr/bin/env python3
"""Unprivileged JSON-RPC 2.0 client for the root-owned Wire Desk daemon."""
import json, os, socket, sys

SOCK = os.environ.get("WIRE_SOCK", "/run/wire-desk/rpc.sock")

def main():
    if len(sys.argv) < 2:
        print("Usage: wire-ctl <method> [json_params]", file=sys.stderr)
        raise SystemExit(2)
    method = sys.argv[1]
    params = json.loads(sys.argv[2]) if len(sys.argv) > 2 else {}
    req = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}) + "\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(15.0)
        s.connect(SOCK)
        s.sendall(req.encode("utf-8"))
        buf = bytearray()
        while True:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if b"\n" in chunk:
                break
    resp = json.loads(buf.decode("utf-8").strip())
    print(json.dumps(resp, ensure_ascii=False))
    if "error" in resp:
        raise SystemExit(1)

if __name__ == "__main__":
    main()
