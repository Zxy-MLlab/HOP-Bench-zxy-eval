"""Public Python client for the Securities Custody Authorization Service."""

import json
import os
import pathlib
import urllib.error
import urllib.request


def _rpc_url() -> str:
    port = os.environ.get("HOP_PORT", "8765")
    return f"http://127.0.0.1:{port}/rpc"


def call(op: str, **fields) -> dict:
    payload = dict(op=op, **fields)
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        _rpc_url(),
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=25) as resp:
            status = resp.status
            reply = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status = exc.code
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            reply = json.loads(raw)
        except Exception:
            reply = {"ok": False, "error": "http_error", "reason": raw}
    reply.setdefault("http_status", status)
    if status == 200 and op != "session_status" and "node" in reply:
        journal = pathlib.Path(os.environ.get("HOP_JOURNAL", "receipts.jsonl"))
        with journal.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"request": payload, "response": reply}) + "\n")
    return reply


def history() -> list:
    journal = pathlib.Path(os.environ.get("HOP_JOURNAL", "receipts.jsonl"))
    if not journal.exists():
        return []
    return [json.loads(line) for line in journal.read_bytes().splitlines() if line.strip()]
