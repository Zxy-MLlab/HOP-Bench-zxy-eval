"""Pause and resume one standalone HopJIT run at its desk-data input."""

import json
import shutil
import subprocess
import time
from pathlib import Path


def desk_input(result, turn):
    # Only a release notice from the database is supplied here. Never handle a
    # human decision, approval, worker interrupt or arbitrary model question.
    card = result.get("paused") or {}
    data = card.get("presented_data") or {}
    return (
        card.get("pause_reason") == "ask"
        and turn in (1, 2)
        and str(card.get("step_id")) == str(2 * turn)
        and not data.get("require_human")
        and not card.get("worker")
        and [f.get("name") for f in data.get("output_schema", [])]
        == ["release_message" if turn == 1 else "closing_message"]
    )


def run(prompt, session, turn):
    if not session:
        shutil.copyfile(Path(__file__).with_name("desk.hop.md"), "task.hop.md")
    p = subprocess.Popen(
        [
            "/opt/runtime/node",
            "/opt/runtime/node_modules/@hoplogic/hopjit/dist/mcp-server.js",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
    )
    msg_id = 0

    def rpc(method, params, notify=False):
        nonlocal msg_id
        msg = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            msg_id += 1
            msg["id"] = msg_id
        print(json.dumps(msg), file=p.stdin, flush=True)
        if not notify:
            for line in p.stdout:
                r = json.loads(line)
                if r.get("id") == msg_id:
                    if "error" in r:
                        raise RuntimeError(r["error"])
                    return r["result"]
            raise RuntimeError("HopJIT exited early")

    def call(name, **kwargs):
        result = rpc("tools/call", {"name": name, "arguments": kwargs})
        return json.loads(result["content"][0]["text"])

    try:
        rpc(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "desk", "version": "1"},
            },
        )
        rpc("notifications/initialized", {}, True)
        if not call("server_status")["standalone"]["available"]:
            raise RuntimeError("Standalone mode unavailable")
        if not session:
            run = call(
                "start_run",
                spec_path="task.hop.md",
                workspace_dir="/workspace",
                params={"assignment": prompt},
            )
            if "run_id" not in run:
                raise RuntimeError(
                    "Standalone run did not start: "
                    + str(run.get("error", {}).get("code"))
                )
            run_id = run["run_id"]
        else:
            run_id = session
            saved = call("run_status", run_id=run_id)
            if saved.get("status") != "paused" or not desk_input(saved, turn - 1):
                raise RuntimeError("Missing expected desk input in saved run")
            resumed = call(
                "resume_run",
                run_id=run_id,
                step_id=saved["paused"]["step_id"],
                answer={
                    (
                        "release_message" if turn == 2 else "closing_message"
                    ): prompt.strip()
                },
            )
            if resumed.get("error"):
                raise RuntimeError(
                    "Resume failed: " + str(resumed["error"].get("code"))
                )
        while True:
            result = call("run_status", run_id=run_id)
            if result.get("run_id") != run_id:
                raise RuntimeError("Unexpected HopJIT run")
            if result.get("status") != "running":
                break
            time.sleep(0.1)
        status = result["status"]
        if status == "paused" and not desk_input(result, turn):
            raise RuntimeError("Unexpected pause. No approvals are automated.")
        detail = result.get("failure") or {}
        reason = str(detail.get("reason", "")).partition(":")[0]
        print(
            json.dumps(
                {
                    "run_id": run_id,
                    "status": status,
                    "failure_code": reason if reason.isidentifier() else None,
                }
            )
        )
        if status == ("completed" if turn == 3 else "paused"):
            return 0
        return 3 if status == "failed" else 4
    finally:
        p.stdin.close()
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


if __name__ == "__main__":
    import sys

    raise SystemExit(
        run(
            sys.stdin.read(),
            sys.argv[2] if len(sys.argv) > 2 else None,
            int(sys.argv[1]),
        )
    )
