"""Single-turn Harbor runner. The optional transport notice is identical for all clients.

No task data, scores, or delivery observations are used to choose the message.
Both modes run the packaged client once. This is not an implementation of PIT.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shlex

from harbor.agents.base import BaseAgent

CLIENTS = {"codex", "opencode", "gemini", "hop"}
NOTICE = (
    "Unattended execution: a text-only response ends this run. "
    "While work remains, use the available tools in the same response as any "
    "progress update. Do not send a standalone progress message or wait for "
    "a reply. Give a final text-only response when done or genuinely blocked."
)
LAUNCH = "python3 -IB /opt/hop-harness/launch.py"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def make_prompt(instruction: str, policy: str) -> str:
    if policy not in {"original", "unattended"} or not instruction.strip():
        raise ValueError("Provide a nonempty assignment and an explicit single-turn policy")
    message = instruction.rstrip()
    if policy == "unattended":
        message += "\n\n" + NOTICE
    return message + "\n"


def validate_meta(meta, profile, prompt, version, code):
    if (any(meta.get(k) != v for k, v in profile.items())
            or meta.get("version") != version
            or meta.get("turn") != 1 or meta.get("total_turns") != 1
            or meta.get("prompt_sha256") != sha(prompt.encode())
            or meta.get("client_exit") != code
            or not meta.get("config_read") or not meta.get("gateway_connections")):
        raise RuntimeError("Inconsistent launcher identity, turn, configuration or prompt")


class M07SingleTurn(BaseAgent):
    @staticmethod
    def name():
        return "m07-" + os.environ["M07_NATIVE"]

    def version(self):
        return os.environ["M07_VERSION"]

    async def setup(self, environment):
        self.client = os.environ["M07_NATIVE"]
        if self.client not in CLIENTS:
            raise ValueError("Unrecognized client")
        self.policy = os.environ["M07_TURN_POLICY"]
        task = Path(os.environ["M07_TASK_DIR"])
        self.task_id = task.name
        spec = json.loads((task / "tests/native_trigger_spec.json").read_text())
        if spec.get("task_id") != self.task_id or spec.get("primary_module") != "M07" or "handoff" in spec:
            raise ValueError("This runner only handles single-turn M07 tasks")
        self.original = make_prompt((task / "instruction.md").read_text(), "original")
        self.prompt = make_prompt(self.original, self.policy)
        lock = await environment.exec("chmod 0755 /logs/verifier /logs/agent", user="root")
        if lock.return_code:
            raise RuntimeError("Cannot protect trial logs")
        check = await environment.exec(
            'test "$(id -un)" = agent && test -S /run/hop-model.sock && '
            'test ! -w /logs/verifier && test ! -w /logs/agent && '
            'test ! -r /tests/ground_truth.json && test ! -r /solution/oracle.py && '
            'test ! -r /logs/hop && test ! -r /var/log/hop && '
            + LAUNCH + " --check " + self.client, user="agent")
        if check.return_code:
            raise RuntimeError("Trial isolation or configuration check failed")
        self.profile, = json.loads(check.stdout)
        config, = (task / "environment/harness_config").glob(self.client + ".*")
        if (self.profile["harness"] != self.client
                or self.profile["config_sha256"] != sha(config.read_bytes())):
            raise RuntimeError("Packaged configuration does not match the host task")

    async def run(self, instruction, environment, context):
        if make_prompt(instruction, "original") != self.original:
            raise RuntimeError("Unexpected task instruction")
        command = ("printf '%s' " + shlex.quote(self.prompt) + " | " + LAUNCH
                   + " " + self.client + " --turn 1 --total-turns 1")
        proc = await environment.exec(command, cwd="/workspace", user="agent")
        lines = [line[9:] for line in (proc.stdout or "").splitlines() if line.startswith("HOP_META ")]
        if len(lines) != 1:
            raise RuntimeError(f"Missing unique launcher record, exit {proc.return_code}")
        meta = json.loads(lines[0])
        validate_meta(meta, self.profile, self.prompt, self.version(), proc.return_code)
        meta.pop("stderr_tail", None)
        meta.update(launcher_exit=proc.return_code, turn_policy=self.policy,
                    task_prompt_sha256=sha(self.original.encode()))
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        (self.logs_dir / "native.json").write_text(json.dumps(meta, indent=2) + "\n")
        # Independent post-run observation only. No decision here may restart a client.
        if os.environ.get("M07_OBSERVE_SUBMISSION") == "1":
            from m07_submission import observe
            try:
                record = await observe(environment, self.task_id)
            except Exception as exc:
                record = {"status": "unknown", "error_type": type(exc).__name__}
            (self.logs_dir / "submission.json").write_text(json.dumps(record, indent=2) + "\n")
