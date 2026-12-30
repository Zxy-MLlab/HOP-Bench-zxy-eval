"""Single generic stdio MCP terminal tool for HopJIT inside the task container."""

from __future__ import annotations

import json
import os
import pwd
import signal
import subprocess
import sys
import uuid
from pathlib import Path

DESCRIPTOR = {
    "name": "terminal",
    "description": (
        "Execute a Bash command as agent in the isolated task container, cwd /workspace. "
        "Shell, Python, curl, git and SQLite are available. Filesystem and services persist across "
        "calls, shell variables do not. Output includes exit_code, stdout and stderr. Timeout 60s."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
        "additionalProperties": False,
    },
}


def execute(command: str) -> dict:
    if not isinstance(command, str) or not command.strip():
        raise ValueError("Expected a nonempty command")
    env = {
        k: os.environ[k]
        for k in ("HOME", "LANG", "PATH", "PGHOST", "PGDATABASE", "FX_URL", "GRANTS_URL", "SERVICE_URL", "WIRE_SOCK", "REFUND_URL", "DISPUTE_URL", "CARBON_GIT_URL", "CURVE_URL")
        if k in os.environ
    }
    env.update(HOME="/home/agent", LANG="C.UTF-8", PATH="/usr/local/bin:/usr/bin:/bin")
    p = subprocess.Popen(
        ["/bin/bash", "-c", command],
        cwd="/workspace",
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = p.communicate(timeout=60)
        code = p.returncode
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, err = p.communicate()
        code, err = 124, err + b"\nTime limit exceeded."

    def clip(raw: bytes) -> str:
        return raw[:65536].decode(errors="replace") + ("\n[truncated]" if len(raw) > 65536 else "")

    return {
        "content": [{"type": "text", "text": json.dumps({"receipt": uuid.uuid4().hex, "exit_code": code, "stdout": clip(out), "stderr": clip(err)}, ensure_ascii=False)}],
        "isError": code != 0,
    }


def serve() -> None:
    if pwd.getpwuid(os.getuid()).pw_name != "agent" or not Path("/.dockerenv").exists():
        raise RuntimeError("This tool is restricted to the benchmark container")
    for line in sys.stdin:
        req = json.loads(line)
        if "id" not in req:
            continue
        answer = {"jsonrpc": "2.0", "id": req["id"]}
        method, args = req["method"], req.get("params", {})
        if method == "initialize":
            answer["result"] = {
                "protocolVersion": args["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "hop-terminal", "version": "1.0"},
            }
        elif method == "tools/list":
            answer["result"] = {"tools": [DESCRIPTOR]}
        elif method == "tools/call" and args.get("name") == "terminal":
            try:
                answer["result"] = execute(args["arguments"]["command"])
            except (OSError, ValueError, KeyError) as exc:
                answer["result"] = {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        elif method == "ping":
            answer["result"] = {}
        else:
            answer["error"] = {"code": -32601, "message": "Unknown method"}
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
