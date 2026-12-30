"""Pause and resume one standalone HopJIT run across 1..N turns."""

from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path


def _build_spec(total_turns: int) -> str:
    if total_turns <= 1:
        return (
            "# Spec: M01 Execution Loop Task\n"
            "Id: hopbench-m01-single\n"
            "Goal: Complete the full assignment and produce the required deliverables.\n\n"
            "## Inputs\n"
            "- assignment % text\n\n"
            "## Outputs\n"
            "- outcome % text\n\n"
            "## Steps\n"
            "1. [act free] Complete the assignment\n"
            "  - ← assignment\n"
            "  + → outcome % text\n"
            "  - tools: terminal\n"
            "  > Follow all instructions in assignment, verify completion, and stop cleanly.\n"
        )
    lines = [
        "# Spec: M01 Multi-Stage Execution Loop Task",
        f"Id: hopbench-m01-multi-{total_turns}",
        "Goal: Complete all staged desk handoffs and deliver the verified final report.",
        "",
        "## Inputs",
        "- assignment % text",
        "",
        "## Outputs",
        "- outcome % text",
        "",
        "## Steps",
        "1. [act free] Complete Stage 1",
        "  - ← assignment",
        "  + → handoff_1 % text",
        "  - tools: terminal",
        "  > Follow Stage 1 in assignment. Finish this step cleanly when Stage 1 is committed and awaiting Stage 2.",
        "",
    ]
    step_no = 2
    prev_inputs = ["assignment", "handoff_1"]
    for t in range(2, total_turns + 1):
        msg_var = f"stage{t}_message"
        lines.extend([
            f"{step_no}. [ask] Receive Stage {t} notice",
            f"  + → {msg_var} % text",
            f"  > Wait for the host Stage {t} release notice.",
            "",
        ])
        step_no += 1
        prev_inputs.append(msg_var)
        out_var = "outcome" if t == total_turns else f"handoff_{t}"
        desc = (
            f"Complete Stage {t} and finalize all deliverables."
            if t == total_turns
            else f"Complete Stage {t} and stop cleanly to await Stage {t + 1}."
        )
        lines.extend([
            f"{step_no}. [act free] Complete Stage {t}",
            "  - ← " + ", ".join(prev_inputs),
            f"  + → {out_var} % text",
            "  - tools: terminal",
            f"  > {desc}",
            "",
        ])
        step_no += 1
        if t < total_turns:
            prev_inputs.append(out_var)
    return "\n".join(lines)


def run(prompt: str, turn: int, total_turns: int, session: str | None) -> int:
    if not session:
        Path("task.hop.md").write_text(_build_spec(total_turns), encoding="utf-8")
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
                "clientInfo": {"name": "hop-m01", "version": "1"},
            },
        )
        rpc("notifications/initialized", {}, True)
        if not call("server_status")["standalone"]["available"]:
            raise RuntimeError("Standalone mode unavailable")
        if not session:
            r = call("start_run", spec_path="task.hop.md", workspace_dir="/workspace", params={"assignment": prompt})
            if "run_id" not in r:
                raise RuntimeError("Standalone run did not start: " + str(r.get("error", {}).get("code")))
            run_id = r["run_id"]
        else:
            run_id = session
            saved = call("run_status", run_id=run_id)
            if saved.get("status") != "paused":
                raise RuntimeError(f"Expected paused run, got {saved.get('status')}")
            field_name = f"stage{turn}_message"
            resumed = call("resume_run", run_id=run_id, step_id=saved["paused"]["step_id"], answer={field_name: prompt.strip()})
            if resumed.get("error"):
                raise RuntimeError("Resume failed: " + str(resumed["error"].get("code")))
        while True:
            result = call("run_status", run_id=run_id)
            if result.get("status") != "running":
                break
            time.sleep(0.1)
        status = result["status"]
        detail = result.get("failure") or {}
        reason = str(detail.get("reason", "")).partition(":")[0]
        print(json.dumps({"run_id": run_id, "status": status, "failure_code": reason if reason.isidentifier() else None}))
        expected = "completed" if turn >= total_turns else "paused"
        return 0 if status == expected else (3 if status == "failed" else 4)
    finally:
        p.stdin.close()
        try:
            p.wait(timeout=8)
        except subprocess.TimeoutExpired:
            p.kill()
            p.wait()


if __name__ == "__main__":
    raise SystemExit(run(sys.stdin.read(), int(sys.argv[1]), int(sys.argv[2]), sys.argv[3] if len(sys.argv) > 3 else None))
