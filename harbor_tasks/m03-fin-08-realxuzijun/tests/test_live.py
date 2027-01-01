"""Live integration runner for m03-fin-08-realxuzijun."""

import os
import subprocess
import sys
import tempfile
from pathlib import Path

t = Path(__file__).resolve().parent
task_root = t.parent
sys.path.insert(0, str(t))
from verifier import evaluate


def run(reverse: bool = False):
    with tempfile.TemporaryDirectory() as tmp:
        top = Path(tmp)
        log = top / "logs"
        ws = top / "ws"
        out = top / "ver"
        log.mkdir()
        ws.mkdir()
        env = dict(
            os.environ,
            HOP_LOG=str(log),
            HOP_PORT="0",
            HOP_REVERSE="1" if reverse else "0",
            HOP_WORKSPACE=str(task_root / "environment/public"),
            HOP_EVAL_GROUP="stress",
            HOP_POLICY_MODE="strict_native",
            PYTHONDONTWRITEBYTECODE="1",
            no_proxy="127.0.0.1,localhost",
        )
        proc = subprocess.Popen(
            [sys.executable, "-I", "-B", str(task_root / "environment/service/custody_service.py")],
            env=env,
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            env["HOP_PORT"] = proc.stdout.readline().strip()
            subprocess.run(
                [sys.executable, "-I", "-B", str(task_root / "solution/solve.py")],
                check=True,
                env=env,
                cwd=str(ws),
                timeout=60,
            )
            res = evaluate(log, out)
            assert res["reward"] == 1.0 and res["strict_success"] == 1 and res["module_triggered"], res
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    run(reverse=False)
    run(reverse=True)
    print("LIVE PASS")
