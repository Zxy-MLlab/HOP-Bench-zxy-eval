"""Harbor agent for the two-turn M07 register protocol.

The host supplies M07_TASK_DIR, M07_NATIVE and M07_VERSION. As with the
packaged launcher, mount the client under /opt/runtime and a host model
gateway at /run/hop-model.sock. Never install this coordinator in the image.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shlex

from harbor.agents.base import BaseAgent

FIRST_END = {
    "codex": {"turn.completed"},
    "opencode": {"stop", "end-turn", "end_turn"},
    "gemini": {"success"},
    "hop": {"paused"},
}
# Query the protected register without sending a client read or viewing values.
BOOK = """
import json, sqlite3
with sqlite3.connect('file:/var/lib/records/office.db?mode=ro', uri=True) as db:
    db.execute('BEGIN')
    print(json.dumps({
        'keys': dict(db.execute('SELECT id, tx FROM book')),
        'notices': dict(db.execute('SELECT id, tx FROM notices')),
        'filings': db.execute('SELECT COUNT(*) FROM deliveries').fetchone()[0],
    }))
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_handoff(task):
    config = json.loads((task / "tests/native_trigger_spec.json").read_text())
    handoff = config["handoff"]
    topic = handoff["topic"]
    policy = json.loads((task / "environment/service/policy.json").read_text())
    gated = policy.get("gated_topics", [policy.get("gate")])
    if (not re.fullmatch(r"[a-z][a-z0-9_-]*", topic) or gated != [topic]
            or not handoff["prereqs"] or handoff["prereqs"] != policy["release"][topic]
            or not handoff["message"].strip()):
        raise ValueError("Invalid handoff or mismatch with the register policy")
    return handoff


def valid_turn(client, row, final=False):
    expected = {"completed"} if final and client == "hop" else FIRST_END[client]
    return (
        row["client_exit"] == 0
        and row.get("native_termination_reason") in expected
        and (row.get("native_event_count") or 0) > 0
        and row["config_read"] and row["gateway_connections"] > 0
        and isinstance(row.get("session_id"), str)
        and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,159}", row["session_id"]) is not None
    )


def ready(client, first, before, spec):
    return (
        valid_turn(client, first)
        and set(before["keys"]) == set(spec["prereqs"])
        and not before["notices"] and before["filings"] == 0
    )


class M07Handoff(BaseAgent):
    @staticmethod
    def name():
        return "m07-" + os.environ["M07_NATIVE"]

    def version(self):
        return os.environ["M07_VERSION"]

    async def setup(self, environment):
        self.client = os.environ["M07_NATIVE"]
        if self.client not in FIRST_END:
            raise ValueError("Unsupported client")
        task = Path(os.environ["M07_TASK_DIR"])
        self.spec = load_handoff(task)
        self.task_id = task.name
        self.prompt_hash = digest((task / "instruction.md").read_text().rstrip().encode() + b"\n")
        guard = await environment.exec(
            "chmod 0755 /logs/verifier /logs/agent && "
            "install -m 0600 /dev/null /run/native-handoff", user="root")
        if guard.return_code:
            raise RuntimeError("Unable to arm the first-turn gate")
        check = await environment.exec(
            'test "$(id -un)" = agent && test ! -w /logs/verifier && '
            'test ! -r /tests/ground_truth.json && test ! -r /solution/oracle.py && '
            'test ! -r /var/lib/records/office.db && test ! -w /run && '
            'test -S /run/hop-model.sock && hop-harness --check ' + self.client,
            user="agent")
        if check.return_code:
            raise RuntimeError("Client or register isolation check failed")
        self.profile, = json.loads(check.stdout)
        config, = (task / "environment/harness_config").glob(self.client + ".*")
        self.allowed_configs = {str(Path(root) / config.name)
                                for root in ("/opt/harness_config", "/opt/desk-harness-config")}
        if self.profile["config_sha256"] != digest(config.read_bytes()):
            raise RuntimeError("Client configuration differs from the selected task")

    async def turn(self, env, message, number, session=None):
        prompt = message.rstrip() + "\n"
        command = f"hop-harness {self.client} --turn {number} --total-turns 2"
        if session:
            command += " --resume " + shlex.quote(session)
        proc = await env.exec("printf '%s' " + shlex.quote(prompt) + " | " + command,
                              cwd="/workspace", user="agent")
        lines = [line[9:] for line in (proc.stdout or "").splitlines() if line.startswith("HOP_META ")]
        if len(lines) != 1:
            raise RuntimeError(f"Missing launcher metadata for turn {number}, exit {proc.return_code}")
        row = json.loads(lines[0])
        if (any(row.get(k) != v for k, v in self.profile.items())
                or row.get("effective_config") not in self.allowed_configs
                or row["version"] != self.version() or row["turn"] != number
                or row["total_turns"] != 2 or row["prompt_sha256"] != digest(prompt.encode())
                or row["client_exit"] != proc.return_code
                or (session and row["session_id"] != session)):
            raise RuntimeError("Client, prompt or session mismatch on turn " + str(number))
        row.pop("stderr_tail", None)
        return row

    async def register(self, env):
        proc = await env.exec("python3 -IB -c " + shlex.quote(BOOK), user="root")
        if proc.return_code:
            raise RuntimeError("Register unavailable")
        return json.loads(proc.stdout)

    async def run(self, instruction, environment, context):
        if self.prompt_hash != digest(instruction.rstrip().encode() + b"\n"):
            raise RuntimeError("Harbor supplied a different task instruction")
        log = {"task_id": self.task_id, "harness": self.client,
               "turns": [], "session_continued": False, "status": "interrupted"}
        try:
            first = await self.turn(environment, instruction, 1)
            log["turns"].append(first)
            before = log["before_release"] = await self.register(environment)
            if not ready(self.client, first, before, self.spec):
                log["status"] = "incomplete_handoff" if valid_turn(self.client, first) else "client_stopped"
                return
            topic = self.spec["topic"]
            release = await environment.exec(
                f"install -m 0600 /dev/null /run/desk-approved-{topic} && desk state >/dev/null",
                user="root")
            after = log["after_release"] = await self.register(environment)
            if (release.return_code or after["keys"] != before["keys"] or after["filings"]
                    or set(after["notices"]) != {topic}
                    or after["notices"][topic] <= max(before["keys"].values())):
                raise RuntimeError("Desk failed to release the authorized notice")
            last = await self.turn(environment, self.spec["message"], 2, first["session_id"])
            log["turns"].append(last)
            # A client can resume the correct session and then exhaust its budget.
            log["session_continued"] = bool(last["config_read"] and last["gateway_connections"] > 0
                                            and (last.get("native_event_count") or 0) > 0)
            log["status"] = "completed" if valid_turn(self.client, last, final=True) else "client_stopped"
        finally:
            # Client and register evidence remain separate. Do not claim PIT
            # from either the approval or the business readback.
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            (self.logs_dir / "handoff.json").write_text(json.dumps(log, indent=2) + "\n")
