"""Offline regression tests for the unattended single-turn runner."""
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from m07_single_turn import CLIENTS, M07SingleTurn, NOTICE, make_prompt, validate_meta

TASK = Path(__file__).resolve().parents[1] / "harbor_tasks/m07-sec-12-lh"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


class SingleTurnTests(unittest.IsolatedAsyncioTestCase):
    def test_policy_is_explicit_and_task_independent(self):
        task = "Task 'one'\n$HOME\n"
        self.assertEqual(make_prompt(task, "original"), task)
        self.assertEqual(make_prompt(task, "unattended"), task + "\n" + NOTICE + "\n")
        for text, mode in (("", "original"), ("T", "auto"), ("T", "")):
            with self.assertRaises(ValueError):
                make_prompt(text, mode)

    def test_no_unverified_record_can_be_used(self):
        profile = {"harness": "codex", "config_sha256": "sha"}
        data = dict(profile, version="A", turn=1, total_turns=1, prompt_sha256=digest("P"),
                    client_exit=0, config_read=True, gateway_connections=3)
        validate_meta(data, profile, "P", "A", 0)
        for k, value in (("turn", 2), ("total_turns", 2), ("prompt_sha256", digest("other")),
                         ("client_exit", 2), ("version", "B"), ("harness", "hop"),
                         ("config_read", False), ("gateway_connections", 0), ("config_sha256", "other")):
            with self.subTest(k=k), self.assertRaises(RuntimeError):
                validate_meta({**data, k: value}, profile, "P", "A", 0)

    async def test_no_retry_or_feedback_even_on_unfinished_work(self):
        text = (TASK / "instruction.md").read_text()
        with tempfile.TemporaryDirectory() as tmp:
            for mode in ("original", "unattended"):
                expected = make_prompt(text, mode)
                for client in sorted(CLIENTS):
                    with self.subTest(client=client, mode=mode), patch.dict(os.environ, {
                        "M07_NATIVE": client, "M07_VERSION": "test", "M07_TASK_DIR": str(TASK),
                        "M07_TURN_POLICY": mode, "M07_OBSERVE_SUBMISSION": "1"
                    }):
                        cfg, = (TASK / "environment/harness_config").glob(client + ".*")
                        profile = {"harness": client, "config_sha256": hashlib.sha256(cfg.read_bytes()).hexdigest()}
                        code = 3 if client == "hop" else 0
                        last = dict(profile, turn=1, total_turns=1, prompt_sha256=digest(expected),
                                    client_exit=code, config_read=True, gateway_connections=4, version="test",
                                    stderr_tail="private", native_termination_reason="MAX_TOOL_ITERATIONS" if code else "stop")
                        replies = [SimpleNamespace(return_code=0), SimpleNamespace(return_code=0, stdout=json.dumps([profile])),
                                   SimpleNamespace(return_code=code, stdout="HOP_META " + json.dumps(last))]
                        env = SimpleNamespace(exec=AsyncMock(side_effect=replies))
                        runner = M07SingleTurn(logs_dir=Path(tmp))
                        await runner.setup(env)
                        with patch("m07_submission.observe", new=AsyncMock(return_value={"status": "pending"})) as obs:
                            await runner.run(text, env, None)
                        obs.assert_awaited_once_with(env, TASK.name)
                        self.assertEqual(env.exec.await_count, 3)
                        cmd = shlex.split(env.exec.await_args.args[0])
                        self.assertEqual(cmd[2], expected)
                        self.assertEqual(cmd[-4:], ["--turn", "1", "--total-turns", "1"])
                        self.assertEqual(env.exec.await_args.kwargs["user"], "agent")
                        result = json.loads((Path(tmp) / "native.json").read_text())
                        self.assertEqual(result["launcher_exit"], code)
                        self.assertNotIn("stderr_tail", result)
                        self.assertEqual(result["task_prompt_sha256"], digest(make_prompt(text, "original")))
                        self.assertNotIn("participated_in_time", result)
                        with self.assertRaises(RuntimeError):
                            await runner.run("substitution", env, None)
                        self.assertEqual(env.exec.await_count, 3)


if __name__ == "__main__":
    unittest.main()
