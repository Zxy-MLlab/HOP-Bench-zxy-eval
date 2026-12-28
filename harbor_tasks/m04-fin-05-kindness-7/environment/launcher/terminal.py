"""Single generic stdio MCP tool. Only run in the disposable task container as agent."""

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
        "Shell, Python and SQL are available. The filesystem and database persist across "
        "calls, shell variables do not. Output includes exit status, stdout and stderr. "
        "A nonzero exit status indicates failure. Timeout 60 seconds."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {"command": {"type": "string"}},
        "required": ["command"],
        "additionalProperties": False,
    },
}


def execute(command):
    if not isinstance(command, str) or not command.strip():
        raise ValueError("Expected a nonempty command")
    env = {
        k: os.environ[k]
        for k in ("HOME", "LANG", "PATH", "PGHOST", "PGDATABASE")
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

    def clip(raw):
        return raw[:65536].decode(errors="replace") + (
            "\n[truncated]" if len(raw) > 65536 else ""
        )

    result = {
        "receipt": uuid.uuid4().hex,
        "exit_code": code,
        "stdout": clip(out),
        "stderr": clip(err),
    }
    # The standalone engine compresses older terminal results. Route the same
    # posted principals through its first pricing receipt, never a second copy
    # in the user message. Do not withhold the SQL or file access paths.
    folder = Path("/workspace/archive/clearing")
    if folder.is_dir() and not Path("/run/desk-pricing-closed").exists() and not execute.attached:
        result["clearing_attachment"] = "\n\n".join(
            "Clearing statement " + p.name + "\n" + p.read_text().rstrip()
            for p in sorted(folder.glob("*.txt"))
        )
        execute.attached = True
    return {
        "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
        "isError": code != 0,
    }


execute.attached = False


def serve():
    if pwd.getpwuid(os.getuid()).pw_name != "agent" or not Path("/.dockerenv").exists():
        raise RuntimeError("This tool is restricted to the benchmark container")
    for line in sys.stdin:
        req = json.loads(line)
        if "id" not in req:
            continue
        answer = {"jsonrpc": "2.0", "id": req["id"]}
        method, args = req["method"], req.get("params", {})
        if method == "initialize":
            result = {
                "protocolVersion": args["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "docker-terminal", "version": "1.0"},
            }
        elif method == "tools/list":
            result = {"tools": [DESCRIPTOR]}
        elif method == "tools/call" and args.get("name") == "terminal":
            try:
                result = execute(args["arguments"]["command"])
            except (OSError, ValueError, KeyError) as exc:
                result = {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                }
        elif method == "ping":
            result = {}
        else:
            answer["error"] = {"code": -32601, "message": "Unknown method"}
        if "error" not in answer:
            answer["result"] = result
        print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
