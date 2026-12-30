#!/usr/bin/env python3
"""Isolated Harbor launcher. Client binaries and the model socket are read-only mounts."""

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
CONFIG_DIR = Path("/opt/desk-harness-config")
SOCKET = Path("/run/desk-model.sock")
RUNTIME = Path("/opt/runtime")
VERSIONS = {
    "codex": "0.177.4",
    "opencode": "1.19.6",
    "gemini": "0.73.0",
    "hop": "0.21.0",
}


def settings(name):
    suffix = {"codex": "toml", "hop": "yaml"}.get(name, "json")
    path = CONFIG_DIR / f"{name}.{suffix}"
    raw = path.read_bytes()
    cfg = tomllib.loads(raw.decode()) if name == "codex" else json.loads(raw)
    if name == "codex":
        threshold = cfg["model_auto_compact_token_limit"]
    elif name == "opencode":
        provider, model = cfg["model"].split("/", 1)
        limits = cfg["provider"][provider]["models"][model]["limit"]
        threshold = limits["input"] - cfg["compaction"]["reserved"]
        if not cfg["compaction"]["auto"]:
            raise ValueError("OpenCode auto compaction disabled")
    elif name == "gemini":
        if cfg["model"]["name"] != "gemini-2.5-flash":
            raise ValueError("Check the model window before changing the Gemini CLI label")
        threshold = 1048576 * cfg["model"]["compressionThreshold"]
    else:
        threshold = cfg["resource_limits"]["max_context_tokens"] * 0.8
    if threshold <= 0:
        raise ValueError(f"{name} has an inconsistent trigger setting")
    return path, dict(
        harness=name,
        version=VERSIONS[name],
        threshold=int(threshold),
        config_sha256=hashlib.sha256(raw).hexdigest(),
    )


class Relay(socketserver.BaseRequestHandler):
    def handle(self):
        with socket.socket(socket.AF_UNIX) as remote:
            remote.connect(str(SOCKET))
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


def configure(name, path, home, session, turn):
    env = dict(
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
        if session:
            if not link.is_symlink() or link.resolve() != path:
                raise RuntimeError("Session profile changed")
        else:
            base.mkdir(exist_ok=True)
            link.symlink_to(path)
        env["CODEX_HOME"] = str(base)
        cmd = [
            RUNTIME / "codex",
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
            RUNTIME / "opencode",
            "run",
            "--format",
            "json",
            "--title",
            "m06-fin-15-dhtaaa123",
            "--auto",
        ]
    elif name == "gemini":
        base = home / ".gemini"
        link = base / "settings.json"
        if session:
            if not link.is_symlink() or link.resolve() != path:
                raise RuntimeError("Session profile changed")
        else:
            base.mkdir(exist_ok=True)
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
            RUNTIME / "node",
            RUNTIME / "node_modules/@google/gemini-cli/bundle/gemini.js",
            "-p",
            "Follow the task supplied on stdin.",
            "-y",
            "--skip-trust",
            "--output-format",
            "stream-json",
        ]
    else:
        env.update(HOPJIT_CONFIG=str(path), LOCAL_TRANSPORT="local-only")
        cmd = ["/usr/local/bin/python3", "-IB", HERE / "standalone.py", str(turn)]
    if session:
        if name == "codex":
            cmd = [
                cmd[0], "exec", "resume", "--skip-git-repo-check", "--json",
                "--dangerously-bypass-approvals-and-sandbox", session, "-",
            ]
        elif name == "opencode":
            cmd = [cmd[0], "run", "--format", "json", "--auto", "--session", session]
        elif name == "gemini":
            cmd.extend(["--resume", session])
        else:
            cmd.append(session)
    return cmd, env


def client_version(name, cmd, env):
    if name in {"codex", "opencode"}:
        return subprocess.check_output([cmd[0], "--version"], env=env, timeout=25, text=True).strip().split()[-1]
    pkg = "@google/gemini-cli" if name == "gemini" else "@hoplogic/hopjit"
    return json.loads((RUNTIME / "node_modules" / pkg / "package.json").read_text())["version"]


def session_store_info(name, home):
    try:
        if name == "codex":
            files = sorted(home.rglob("rollout-*.jsonl"))
            return dict(kind="codex_rollout", files=len(files), bytes=sum(p.stat().st_size for p in files))
        if name == "opencode":
            db = home / ".local/share/opencode/opencode.db"
            if db.is_file():
                with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
                    n = con.execute("SELECT count(*) FROM message").fetchone()[0]
                return dict(kind="opencode_db", files=1, bytes=db.stat().st_size, items=n)
            return dict(kind="opencode_db", files=0, bytes=0, items=0)
        if name == "gemini":
            files = sorted((home / ".gemini").rglob("session-*.json")) if (home / ".gemini").exists() else []
            return dict(kind="gemini_session", files=len(files), bytes=sum(p.stat().st_size for p in files))
        files = sorted(Path(".hoplog").rglob("*.yaml")) if Path(".hoplog").exists() else []
        return dict(kind="hoplog", files=len(files), bytes=sum(p.stat().st_size for p in files))
    except (OSError, sqlite3.Error):
        return dict(kind=name, files=0, bytes=0)


def native_events(name, home, stdout_lines=None):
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


def native_term_reason(name, home, stdout_lines, meta):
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
                return r["type"]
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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("client", choices=VERSIONS, nargs="?")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--resume", metavar="SESSION")
    parser.add_argument("--turn", type=int, choices=[1, 2, 3], default=1)
    args = parser.parse_args()
    if args.check:
        print(json.dumps([settings(n)[1] for n in ([args.client] if args.client else VERSIONS)]))
        return 0
    if not args.client or pwd.getpwuid(os.getuid()).pw_name != "agent" or not Path("/.dockerenv").exists():
        parser.error("Run as agent inside a disposable task container")
    if not SOCKET.is_socket():
        parser.error("No model gateway socket")
    os.chdir("/workspace")
    prompt = sys.stdin.read()
    if not prompt.strip():
        parser.error("Send the complete assignment on stdin")
    name = args.client
    path, meta = settings(name)
    home = Path("/home/agent")
    if bool(args.resume) != (args.turn > 1):
        parser.error("Resume the original session for turns after turn one")
    cmd, env = configure(name, path, home, args.resume, args.turn)
    actual = client_version(name, cmd, env)
    if actual != meta["version"]:
        raise RuntimeError(f"Expected {name} {meta['version']}, got {actual}")
    store_before = session_store_info(name, home)
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0 or libc.inotify_add_watch(fd, os.fsencode(path), 1) < 0:
        raise RuntimeError("Cannot observe configuration reads")
    with Server(("127.0.0.1", 17379), Relay) as proxy:
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        result = subprocess.run(cmd, env=env, input=prompt, text=True, check=False, stdout=subprocess.PIPE)
        proxy.shutdown()
        meta["gateway_connections"] = proxy.connections
    store_after = session_store_info(name, home)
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
            meta.update(hop_status=row["status"], hop_failure=row["failure_code"])
        if session:
            break
    meta.update(
        pid=os.getpid(),
        session_id=session,
        turn=args.turn,
        config_read=bool(select.select([fd], [], [], 0)[0]),
        client_exit=result.returncode,
        prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
        session_store_before=store_before,
        session_store_after=store_after,
    )
    os.close(fd)
    try:
        meta["native_event_count"] = native_events(name, home, result.stdout.splitlines())
        meta["native_termination_reason"] = native_term_reason(name, home, result.stdout.splitlines(), meta)
    except (OSError, ValueError, sqlite3.Error):
        meta["native_event_count"] = None
    print("DESK_META " + json.dumps(meta), flush=True)
    if not meta["config_read"] or not meta["gateway_connections"]:
        return 78
    if not session or args.resume and session != args.resume:
        return 79
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
