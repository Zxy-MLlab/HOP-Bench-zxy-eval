"""POSIX smoke test with the real CLI and solution processes, no model required."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "environment/service"), str(ROOT / "tests")]
import simulator
import verifier


def main():
    if os.name != "posix":
        raise SystemExit("Use Linux or WSL for the executable shebang check.")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        cli = work / "hop"
        shutil.copyfile(ROOT / "environment/public/hop", cli)
        cli.chmod(0o755)
        for script in ROOT.rglob("*.sh"):
            subprocess.run(["sh", "-n", str(script)], check=True)
        with simulator.server(work, 0) as httpd:
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       HOP_PORT=str(httpd.server_port))
            try:
                ready = subprocess.check_output(["hop", "ready"], env=env, cwd=work, timeout=10)
                assert json.loads(ready)["ready"]
                subprocess.run([sys.executable, "-I", str(ROOT / "solution/oracle.py")],
                               cwd=work, env=env, timeout=90, check=True)
            finally:
                httpd.shutdown()
                thread.join()
        result = verifier.verify(work, work / "out")
        assert result["total"] == 100 and result["module_triggered"], result
        print(ROOT.name, result)
        print((work / "out/trigger_report.json").read_text())


if __name__ == "__main__":
    main()
