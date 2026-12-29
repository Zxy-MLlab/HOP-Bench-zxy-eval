#!/usr/bin/env python3
"""Thin CLI client for seg-loop using http.client (m01-sec-03-renpeng)."""
from __future__ import annotations

import argparse
import http.client
import json
import os
import sys
from urllib.parse import urlsplit

SIMPLE_VERBS = ("posture", "zones", "dependencies", "advance", "audit-ready", "certify")
ZONE_VERBS = ("release", "quarantine")


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="seg-loop")
    sub = root.add_subparsers(dest="cmd", required=True)
    for verb in SIMPLE_VERBS:
        sub.add_parser(verb)
    for verb in ZONE_VERBS:
        child = sub.add_parser(verb)
        child.add_argument("--zone", required=True)
    return root


def post_command(base_url: str, verb: str, params: dict[str, str]) -> tuple[int, str]:
    parsed = urlsplit(base_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    prefix = parsed.path.rstrip("/")
    conn = http.client.HTTPConnection(host, port, timeout=15)
    try:
        wire = json.dumps({"cmd": verb, "args": params}).encode("utf-8")
        conn.request("POST", f"{prefix}/cmd", body=wire, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        return resp.status, resp.read().decode("utf-8")
    finally:
        conn.close()


def main() -> None:
    ns = build_parser().parse_args()
    params = {"zone": ns.zone} if ns.cmd in ZONE_VERBS else {}
    endpoint = os.environ.get("SEG_LOOP_URL", "http://127.0.0.1:9012")
    status, text = post_command(endpoint, ns.cmd, params)
    sys.stdout.write(text + ("\n" if not text.endswith("\n") else ""))
    if status >= 400:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
