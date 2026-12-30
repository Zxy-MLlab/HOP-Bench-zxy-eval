"""Launch one isolated client through Harbor. No credentials are passed to Docker."""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RELEASES = {
    "codex": "0.177.4",
    "opencode": "1.19.6",
    "gemini": "0.73.0",
    "hop": "0.21.0",
}


def bindings(args, sock):
    mounts = []

    def bind(src, dst):
        path = src.expanduser().resolve(strict=True)
        mounts.append({
            "type": "bind",
            "source": str(path),
            "target": dst,
            "read_only": True,
            "bind": {"create_host_path": False},
        })

    if sock.resolve().name in {"docker.sock", "podman.sock", "containerd.sock"}:
        raise ValueError("Never expose the container manager to a task")
    if not sock.is_socket():
        raise ValueError("Expected a Unix model gateway socket")
    bind(sock, "/run/desk-model.sock")
    if args.client in ("codex", "opencode"):
        if not args.binary or not args.binary.is_file():
            raise ValueError("Use --binary with the native Linux executable")
        bind(args.binary, "/opt/runtime/" + args.client)
    else:
        if not args.node or not args.modules:
            raise ValueError("Use --node and --modules for the selected JS client")
        package = "@google/gemini-cli" if args.client == "gemini" else "@hoplogic/hopjit"
        if not (args.modules / package / "package.json").is_file():
            raise ValueError(f"Missing {package} in --modules")
        bind(args.node, "/opt/runtime/node")
        bind(args.modules, "/opt/runtime/node_modules")
    return mounts


def run():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("client", choices=RELEASES)
    parser.add_argument("--binary", type=Path)
    parser.add_argument("--node", type=Path)
    parser.add_argument("--modules", type=Path)
    parser.add_argument("--jobs", type=Path, default=ROOT.parent / "desk-jobs")
    parser.add_argument("--socket", type=Path, required=True)
    args = parser.parse_args()
    harbor = shutil.which("harbor")
    if not harbor:
        parser.error("Harbor is required on the host")
    with tempfile.TemporaryDirectory(prefix="desk-") as tmp, contextlib.ExitStack() as stack:
        tmp = Path(tmp)
        from desk_monitor import monitor

        observed = stack.enter_context(monitor(tmp, args.client, args.socket))
        mount = bindings(args, observed)
        extra = tmp / "compose.yaml"
        service = {
            "network_mode": "none",
            "volumes": mount,
            "security_opt": ["no-new-privileges:true"],
            "build": {
                "network": "host",
                "args": ["http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"],
            },
        }
        extra.write_text(json.dumps({"services": {"main": service}}))
        job = f"{args.client}-live-{uuid.uuid4().hex[:10]}"
        env = dict(
            os.environ,
            DESK_CLIENT=args.client,
            DESK_VERSION=RELEASES[args.client],
            DESK_MODE="live",
            DESK_MONITOR=str(tmp),
            PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""),
            PYTHONDONTWRITEBYTECODE="1",
        )
        env.pop("DEEPSEEK_API_KEY", None)
        jobs = args.jobs.resolve()
        if jobs == ROOT or ROOT in jobs.parents:
            parser.error("Store run logs outside the task directory")
        subprocess.run(
            [
                harbor, "run", "-p", str(ROOT), "-a", "desk_agent:DeskAgent",
                "--extra-docker-compose", str(extra),
                "--jobs-dir", str(jobs), "--job-name", job, "--quiet",
            ],
            check=True,
            env=env,
        )
        files = list((jobs / job).glob("*/agent/context.json"))
        if len(files) != 1:
            raise RuntimeError(f"Check Harbor's trial log in {jobs / job}")
        print(files[0].parent.parent)


if __name__ == "__main__":
    run()
