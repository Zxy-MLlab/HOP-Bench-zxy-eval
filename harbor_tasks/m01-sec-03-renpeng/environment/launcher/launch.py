#!/usr/bin/env python3
"""Isolated container launcher for Codex, OpenCode, Gemini CLI, and HopJIT.

Mounted binaries (/opt/runtime) and model socket (/run/hop-model.sock) are read-only.
Never logs raw prompts, tool outputs, or credentials.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import pwd
import select
import socket
import socketserver
import sqlite3
import subprocess
import sys
import threading
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOCKET = Path("/run/hop-model.sock")
RUNTIME = Path("/opt/runtime")


def settings(name: str) -> tuple[Path, dict]:
    suffix = {"codex": "toml", "hop": "yaml"}.get(name, "json")
    path = HERE.parent / "harness_config" / f"{name}.{suffix}"
    raw = path.read_bytes()
    cfg = tomllib.loads(raw.decode()) if name == "codex" else json.loads(raw)
    if name == "codex":
        threshold = int(cfg["model_auto_compact_token_limit"])
    elif name == "opencode":
        provider, model = cfg["model"].split("/", 1)
        limits = cfg["provider"][provider]["models"][model]["limit"]
        threshold = int(limits["input"] - cfg["compaction"]["reserved"])
    elif name == "gemini":
        threshold = int(1048576 * cfg["model"]["compressionThreshold"])
    else:
        threshold = int(cfg["resource_limits"]["max_context_tokens"] * 0.8)
    return path, {
        "harness": name,
        "threshold": threshold,
        "config_sha256": hashlib.sha256(raw).hexdigest(),
    }


class Relay(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        upstream = os.environ.get("HOP_MODEL_UPSTREAM", "").strip()
        if SOCKET.is_socket():
            remote = socket.socket(socket.AF_UNIX)
            remote.connect(str(SOCKET))
        elif upstream and ":" in upstream:
            host, port_s = upstream.rsplit(":", 1)
            remote = socket.create_connection((host, int(port_s)), timeout=360)
        else:
            raise RuntimeError("No model gateway socket or HOP_MODEL_UPSTREAM")
        with remote:
            self.server.connections += 1
            while True:
                ready, _, _ = select.select([remote, self.request], [], [], 360)
                if not ready:
                    return
                for src in ready:
                    buf = src.recv(65536)
                    if not buf:
                        return
                    (self.request if src is remote else remote).sendall(buf)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    connections = 0


def configure(name: str, path: Path, home: Path, session: str | None, turn: int, total_turns: int):
    env = {
        k: os.environ[k]
        for k in ("PGDATABASE", "PGHOST", "HOP_TASK_ID", "HOP_LOG", "HOP_LOG_DIR", "FX_URL", "GRANTS_URL", "LAB_URL", "SERVICE_URL", "WIRE_SOCK", "REFUND_URL", "DISPUTE_URL", "CARBON_GIT_URL", "CURVE_URL")
        if k in os.environ
    }
    env.update(
        HOME=str(home),
        PATH="/opt/runtime:/usr/local/bin:/usr/bin:/bin",
        LANG="C.UTF-8",
        CI="true",
        NO_COLOR="1",
        TERM="dumb",
        SHELL="/bin/bash",
        NO_PROXY="127.0.0.1,localhost",
    )
    if name == "codex":
        base = home / ".codex"
        link = base / "config.toml"
        if not session:
            base.mkdir(exist_ok=True)
            if link.exists() or link.is_symlink():
                link.unlink()
            link.symlink_to(path)
        env["CODEX_HOME"] = str(base)
        cmd = [
            str(RUNTIME / "codex"),
            "exec",
            "--skip-git-repo-check",
            "--json",
            "--dangerously-bypass-approvals-and-sandbox",
            "-",
        ]
    elif name == "opencode":
        env.update(
            OPENCODE_CONFIG=str(path),
            OPENCODE_DISABLE_AUTOUPDATE="1",
            OPENCODE_DISABLE_MODELS_FETCH="1",
            OPENCODE_DISABLE_DEFAULT_PLUGINS="1",
            OPENCODE_DISABLE_SHARE="1",
        )
        cmd = [
            str(RUNTIME / "opencode"),
            "run",
            "--format",
            "json",
            "--title",
            os.environ.get("HOP_TASK_ID", "hop-m01"),
        ]
    elif name == "gemini":
        base = home / ".gemini"
        link = base / "settings.json"
        if not session:
            base.mkdir(exist_ok=True)
            if link.exists() or link.is_symlink():
                link.unlink()
            link.symlink_to(path)
        env.update(
            GEMINI_CLI_HOME=str(home),
            GOOGLE_GENAI_USE_VERTEXAI="true",
            GOOGLE_API_KEY="local-only",
            GOOGLE_VERTEX_BASE_URL="http://127.0.0.1:17379",
            GEMINI_CLI_NO_RELAUNCH="true",
            GEMINI_TELEMETRY_ENABLED="false",
            GEMINI_CLI_TRUST_WORKSPACE="true",
        )
        cmd = [
            str(RUNTIME / "node"),
            str(RUNTIME / "node_modules/@google/gemini-cli/bundle/gemini.js"),
            "-p",
            "Follow the task supplied on stdin.",
            "-y",
            "--output-format",
            "stream-json",
        ]
    else:
        env.update(HOPJIT_CONFIG=str(path), LOCAL_TRANSPORT="local-only")
        cmd = ["/usr/local/bin/python3", "-IB", str(HERE / "standalone.py"), str(turn), str(total_turns)]

    if session:
        if name == "codex":
            cmd = [
                cmd[0],
                "exec",
                "resume",
                "--skip-git-repo-check",
                "--json",
                "--dangerously-bypass-approvals-and-sandbox",
                session,
                "-",
            ]
        elif name == "opencode":
            cmd = [cmd[0], "run", "--format", "json", "--session", session]
        elif name == "gemini":
            cmd.extend(["--resume", session])
        else:
            cmd.append(session)
    return cmd, env


def client_version(name: str, cmd: list[str], env: dict[str, str]) -> str:
    if name in {"codex", "opencode"}:
        return (
            subprocess.check_output([cmd[0], "--version"], env=env, timeout=25, text=True)
            .strip()
            .split()[-1]
        )
    pkg = "@google/gemini-cli" if name == "gemini" else "@hoplogic/hopjit"
    return json.loads((RUNTIME / "node_modules" / pkg / "package.json").read_text())["version"]


def native_events(name: str, home: Path, stdout_lines: list[str] | None = None) -> int | None:
    if name == "codex":
        paths = list(home.rglob("rollout-*.jsonl"))
        if not paths:
            return None
        cnt = 0
        for p in paths:
            for line in p.read_text(errors="replace").splitlines():
                try:
                    obj = json.loads(line)
                    t = obj.get("type")
                    sub = (obj.get("payload") or {}).get("type") if isinstance(obj.get("payload"), dict) else None
                    if t == "turn_context" or (t == "event_msg" and sub in ("task_started", "item_completed", "task_complete")):
                        cnt += 1
                except ValueError:
                    pass
        return cnt
    if name == "opencode":
        db = home / ".local/share/opencode/opencode.db"
        if db.is_file():
            with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
                return con.execute(
                    "SELECT count(*) FROM part WHERE json_extract(data,'$.type') IN ('step-start','step-finish','tool')"
                ).fetchone()[0]
        return None
    if name == "gemini":
        rows = []
        for ln in (stdout_lines or []):
            try:
                rows.append(json.loads(ln))
            except ValueError:
                pass
        return sum(1 for r in rows if isinstance(r, dict) and r.get("type") in ("tool_use", "tool_result", "result"))
    if name == "hop":
        logs = list(Path(".hoplog").rglob("main.yaml"))
        return sum(p.read_text(errors="replace").count("stop_reason:") for p in logs) if logs else None
    return None


def native_term_reason(name: str, home: Path, stdout_lines: list[str], meta: dict) -> str:
    rows = []
    for ln in (stdout_lines or []):
        try:
            r = json.loads(ln)
            if isinstance(r, dict):
                rows.append(r)
        except ValueError:
            pass
    if name == "codex":
        for r in reversed(rows):
            if r.get("type") in ("turn.completed", "turn.failed"):
                return str(r["type"])
        return "unknown"
    if name == "opencode":
        db = home / ".local/share/opencode/opencode.db"
        if db.is_file():
            try:
                with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
                    row = con.execute(
                        "SELECT json_extract(data,'$.reason') FROM part WHERE json_extract(data,'$.type')='step-finish' ORDER BY rowid DESC LIMIT 1"
                    ).fetchone()
                    if row and row[0]:
                        return str(row[0])
            except sqlite3.Error:
                pass
        return "unknown"
    if name == "gemini":
        for r in reversed(rows):
            if r.get("type") == "result" and r.get("status"):
                return str(r["status"])
        return "unknown"
    return str(meta.get("hop_failure") or meta.get("hop_status") or "unknown")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("client", choices=("codex", "opencode", "gemini", "hop"), nargs="?")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--resume", metavar="SESSION")
    ap.add_argument("--turn", type=int, default=1)
    ap.add_argument("--total-turns", type=int, default=3)
    args = ap.parse_args()
    if args.check:
        names = [args.client] if args.client else ["codex", "opencode", "gemini", "hop"]
        print(json.dumps([settings(n)[1] for n in names]))
        return 0
    if not args.client or pwd.getpwuid(os.getuid()).pw_name != "agent" or not Path("/.dockerenv").exists():
        ap.error("Run as agent inside a disposable task container")
    if not SOCKET.is_socket() and not os.environ.get("HOP_MODEL_UPSTREAM"):
        ap.error("No model gateway socket or HOP_MODEL_UPSTREAM")
    os.chdir("/workspace")
    prompt = sys.stdin.read()
    if not prompt.strip():
        ap.error("Send the complete assignment on stdin")
    name = args.client
    path, meta = settings(name)
    home = Path("/home/agent")
    cmd, env = configure(name, path, home, args.resume, args.turn, args.total_turns)
    meta["version"] = client_version(name, cmd, env)
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0 or libc.inotify_add_watch(fd, os.fsencode(path), 1) < 0:
        raise RuntimeError("Cannot observe configuration reads")
    with Server(("127.0.0.1", 17379), Relay) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        result = subprocess.run(cmd, env=env, input=prompt, text=True, check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        proxy.shutdown()
        meta["gateway_connections"] = proxy.connections
    session = None
    for line in result.stdout.splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        if name == "codex" and row.get("type") == "thread.started":
            session = row["thread_id"]
        elif name == "gemini" and row.get("type") == "init":
            session = row["session_id"]
        elif name == "opencode" and row.get("type") == "step_start":
            session = row["sessionID"]
        elif name == "hop" and row.get("run_id"):
            session = row["run_id"]
            meta.update(hop_status=row.get("status"), hop_failure=row.get("failure_code"))
        if session:
            break
    meta.update(
        session_id=session,
        turn=args.turn,
        total_turns=args.total_turns,
        config_read=bool(select.select([fd], [], [], 0)[0]),
        client_exit=result.returncode,
        prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
    )
    os.close(fd)
    try:
        meta["native_event_count"] = native_events(name, home, result.stdout.splitlines())
        meta["native_termination_reason"] = native_term_reason(name, home, result.stdout.splitlines(), meta)
    except (OSError, ValueError, sqlite3.Error):
        meta["native_event_count"] = None
    if result.returncode != 0 and result.stderr:
        meta["stderr_tail"] = result.stderr[-400:]
    print("HOP_META " + json.dumps(meta), flush=True)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
