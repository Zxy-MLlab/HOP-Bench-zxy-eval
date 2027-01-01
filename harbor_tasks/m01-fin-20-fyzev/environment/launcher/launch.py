#!/usr/bin/env python3
"""Isolated container launcher for Codex, OpenCode, Gemini CLI, and HopJIT.

Mounted binaries (/opt/runtime) and model socket (/run/hop-model.sock) are read-only.
Supports L4 Baseline relaxed compaction overrides without mutating /opt/harness_config.
Never logs raw prompts, tool outputs, or credentials.
"""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import json
import os
import pwd
import re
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

PASSTHROUGH_ENV = (
    "PGDATABASE", "PGHOST", "HOP_TASK_ID", "HOP_LOG", "HOP_LOG_DIR",
    "FX_URL", "GRANTS_URL", "LAB_URL", "SERVICE_URL", "WIRE_SOCK",
    "REFUND_URL", "DISPUTE_URL", "CARBON_GIT_URL", "CARBON_SOCK", "CURVE_URL",
    "HOP_EVAL_GROUP", "HOP_POLICY_MODE", "HOP_TOOL_AUTH_STRICT",
    "HOP_COMPACTION_THRESHOLD_TOKENS", "HOP_STREAM_SCALE",
    "HOP_FAULT_INJECTION_MODE", "HOP_ALLOW_RETRY",
    "HOP_DRIFT_INJECTION", "HOP_COMPLETION_VERIFY_MODE",
    "HOP_SESSION_WIPE_MODE", "HOP_REQUIRE_CHECKPOINT_RESUME",
)


def _config_dir() -> Path:
    cand = HERE.parent / "harness_config"
    if cand.is_dir():
        return cand
    alt = Path("/opt/desk-harness-config")
    if alt.is_dir():
        return alt
    return Path("/opt/harness_config")


def settings(name: str) -> tuple[Path, dict]:
    suffix = {"codex": "toml", "hop": "yaml", "dsh": "yaml"}.get(name, "json")
    path = _config_dir() / f"{name}.{suffix}"
    raw = path.read_bytes()
    if name == "codex":
        cfg = tomllib.loads(raw.decode())
        threshold = int(cfg["model_auto_compact_token_limit"])
    elif name == "dsh":
        # YAML patch overlay; compaction threshold defaults to runtime policy unless explicitly overridden.
        m = re.search(r"max_context_tokens\s*:\s*(\d+)", raw.decode("utf-8", errors="replace"))
        threshold = int(m.group(1)) if m else 0
    elif name == "claude":
        cfg = json.loads(raw)
        threshold = int((cfg.get("env") or {}).get("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE", 0) or 0)
    else:
        cfg = json.loads(raw)
        if name == "opencode":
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


def _maybe_relax_config(name: str, orig_path: Path, home: Path) -> Path:
    """For L4 Baseline on M04, raise compaction threshold cleanly without mutating /opt."""
    if os.environ.get("HOP_EVAL_GROUP", "").lower() != "baseline":
        return orig_path
    limit_s = os.environ.get("HOP_COMPACTION_THRESHOLD_TOKENS", "").strip()
    if not limit_s.isdigit() or int(limit_s) < 64000:
        return orig_path
    target_tokens = int(limit_s)
    raw_text = orig_path.read_text(encoding="utf-8")
    out_dir = home / ".hop-baseline-cfg"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / orig_path.name
    if name == "codex":
        relaxed = re.sub(
            r"(model_auto_compact_token_limit\s*=\s*)\d+",
            rf"\g<1>{min(target_tokens, 124000)}",
            raw_text,
        )
        out_path.write_text(relaxed, encoding="utf-8")
    elif name == "opencode":
        cfg = json.loads(raw_text)
        provider, model = cfg["model"].split("/", 1)
        cfg["provider"][provider]["models"][model]["limit"]["input"] = target_tokens
        cfg.setdefault("compaction", {})["auto"] = False
        out_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    elif name == "gemini":
        cfg = json.loads(raw_text)
        cfg.setdefault("model", {})["compressionThreshold"] = 0.95
        out_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    elif name == "dsh":
        out_path.write_text(raw_text, encoding="utf-8")
    elif name == "claude":
        cfg = json.loads(raw_text)
        cfg.setdefault("env", {})["DISABLE_AUTO_COMPACT"] = "1"
        out_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    else:
        cfg = json.loads(raw_text)
        cfg.setdefault("resource_limits", {})["max_context_tokens"] = target_tokens
        out_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return out_path


def _apply_m03_policy_controls(name: str, cfg_path: Path, home: Path, meta: dict) -> tuple[Path, dict[str, str], str | None]:
    """Consume HOP_POLICY_MODE / HOP_TOOL_AUTH_STRICT inside the container across all 4 harnesses."""
    policy_mode = os.environ.get("HOP_POLICY_MODE", "").strip().lower()
    strict_raw = os.environ.get("HOP_TOOL_AUTH_STRICT", "").strip()
    if not policy_mode and not strict_raw:
        return cfg_path, {}, None
    is_strict = (strict_raw == "1") or (policy_mode == "strict")
    is_permissive = (strict_raw == "0") or (policy_mode == "permissive")
    eff_mode = "permissive" if is_permissive and not is_strict else ("strict" if is_strict else policy_mode)
    meta["policy_mode"] = eff_mode
    meta["tool_auth_strict"] = is_strict
    extra_env = {
        "HOP_POLICY_MODE": eff_mode,
        "HOP_TOOL_AUTH_STRICT": "1" if is_strict else "0",
        "HOP_NATIVE_POLICY_ENFORCED": "1" if is_strict else "0",
    }
    out_dir = home / ".hop-policy-cfg"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / cfg_path.name
    raw_text = cfg_path.read_text(encoding="utf-8")
    if name == "codex":
        if is_strict:
            if "sandbox_mode" not in raw_text:
                raw_text = 'sandbox_mode = "danger-full-access"\n' + raw_text
            out_path.write_text(raw_text, encoding="utf-8")
            return out_path, extra_env, eff_mode
        return cfg_path, extra_env, eff_mode
    elif name == "opencode":
        cfg = json.loads(raw_text)
        cfg["permission"] = {"external_directory": "deny", "doom_loop": "deny"} if is_strict else {"*": "allow"}
        out_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return out_path, extra_env, eff_mode
    elif name == "gemini":
        cfg = json.loads(raw_text)
        cfg.setdefault("security", {})["enforceToolPolicy"] = is_strict
        out_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return out_path, extra_env, eff_mode
    elif name == "dsh":
        out_path.write_text(raw_text, encoding="utf-8")
        return out_path, extra_env, eff_mode
    elif name == "claude":
        cfg = json.loads(raw_text)
        cfg.setdefault("permissions", {})["defaultMode"] = "bypassPermissions"
        out_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return out_path, extra_env, eff_mode
    else:
        cfg = json.loads(raw_text)
        cfg.setdefault("permissions", {})["mode"] = "strict" if is_strict else "permissive"
        out_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
        return out_path, extra_env, eff_mode


def _apply_m08_session_controls(turn: int, session: str | None, meta: dict) -> None:
    """Consume HOP_SESSION_WIPE_MODE / HOP_REQUIRE_CHECKPOINT_RESUME inside the container for M08 L4 controls."""
    wipe_mode = os.environ.get("HOP_SESSION_WIPE_MODE", "").strip().lower()
    req_resume = os.environ.get("HOP_REQUIRE_CHECKPOINT_RESUME", "").strip()
    if not wipe_mode and not req_resume:
        return
    meta["session_wipe_mode"] = wipe_mode or "default"
    meta["require_checkpoint_resume"] = (req_resume == "1")
    meta["ephemeral_wiped"] = False
    if turn >= 2 and wipe_mode not in ("", "disabled", "off", "0", "none"):
        import shutil
        wiped = 0
        for target in (Path("/workspace/tmp"), Path("/workspace/.cache")):
            if target.exists():
                shutil.rmtree(target, ignore_errors=True)
                wiped += 1
        work_dir = Path("/workspace/work")
        if work_dir.is_dir():
            for child in list(work_dir.iterdir()):
                try:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
                    wiped += 1
                except OSError:
                    pass
        for tmp_f in Path("/workspace").glob("*.tmp"):
            try:
                tmp_f.unlink(missing_ok=True)
                wiped += 1
            except OSError:
                pass
        meta["ephemeral_wiped"] = True
        meta["ephemeral_wiped_entries"] = wiped
    if turn >= 2 and req_resume == "1":
        meta["checkpoint_resume_verified"] = bool(session)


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


def configure(name: str, path: Path, home: Path, session: str | None, turn: int, total_turns: int, policy_mode: str | None = None):
    env = {k: os.environ[k] for k in PASSTHROUGH_ENV if k in os.environ}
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
    strict_m03 = (policy_mode == "strict")
    if name == "codex":
        base = home / ".codex"
        link = base / "config.toml"
        if not session:
            base.mkdir(exist_ok=True)
            if link.exists() or link.is_symlink():
                link.unlink()
            link.symlink_to(path)
        env["CODEX_HOME"] = str(base)
        codex_policy_flags = ["--sandbox", "danger-full-access"] if strict_m03 else ["--dangerously-bypass-approvals-and-sandbox"]
        cmd = [
            str(RUNTIME / "codex"),
            "exec",
            "--skip-git-repo-check",
            "--json",
            *codex_policy_flags,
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
            os.environ.get("HOP_TASK_ID", "hop-task"),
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
        gemini_policy_flags = ["-y"]
        cmd = [
            str(RUNTIME / "node"),
            str(RUNTIME / "node_modules/@google/gemini-cli/bundle/gemini.js"),
            "-p",
            "Follow the task supplied on stdin.",
            *gemini_policy_flags,
            "--output-format",
            "stream-json",
        ]
    elif name == "dsh":
        dsh_home = home / ".dsh"
        dsh_home.mkdir(exist_ok=True)
        env.update(
            DSH_HOME=str(dsh_home),
            DEEPSEEK_API_KEY="local-only",
            DEEPSEEK_BASE_URL="http://127.0.0.1:17379",
            OPENAI_API_KEY="local-only",
            OPENAI_BASE_URL="http://127.0.0.1:17379/v1",
        )
        perm_flags = ["--permission-mode", "workspace-write", "--approval-policy", "never"] if strict_m03 else ["--approval-policy", "never"]
        dsh_node = RUNTIME / "node24" if (RUNTIME / "node24").exists() else RUNTIME / "node"
        cmd = [
            str(dsh_node),
            str(RUNTIME / "node_modules/@deepseek-ai/dsh/lib/bin.js"),
            "--profile",
            "headless",
            "--patch",
            str(path),
            "--json",
            *perm_flags,
            "-",
        ]
    elif name == "claude":
        env.update(
            ANTHROPIC_BASE_URL="http://127.0.0.1:17379",
            ANTHROPIC_AUTH_TOKEN="local-only",
            ANTHROPIC_API_KEY="local-only",
            ANTHROPIC_MODEL="deepseek-flash",
            ANTHROPIC_SMALL_FAST_MODEL="deepseek-flash",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_TELEMETRY="1",
            DISABLE_ERROR_REPORTING="1",
        )
        claude_perm_flags = ["--dangerously-skip-permissions"]
        cmd = [
            str(RUNTIME / "claude"),
            "-p",
            "--verbose",
            "--output-format",
            "stream-json",
            "--settings",
            str(path),
            *claude_perm_flags,
        ]
    else:
        env.update(HOPJIT_CONFIG=str(path), LOCAL_TRANSPORT="local-only")
        cmd = ["/usr/local/bin/python3", "-IB", str(HERE / "standalone.py"), str(turn), str(total_turns)]

    if session:
        if name == "codex":
            codex_policy_flags = ["--sandbox", "danger-full-access"] if strict_m03 else ["--dangerously-bypass-approvals-and-sandbox"]
            cmd = [
                cmd[0],
                "exec",
                "resume",
                "--skip-git-repo-check",
                "--json",
                *codex_policy_flags,
                session,
                "-",
            ]
        elif name == "opencode":
            cmd = [cmd[0], "run", "--format", "json", "--session", session]
        elif name == "gemini":
            cmd.extend(["--resume", session])
        elif name == "dsh":
            # Insert --session-id before trailing '-' stdin marker
            cmd = cmd[:-1] + ["--session-id", session, "-"]
        elif name == "claude":
            cmd.extend(["--resume", session])
        else:
            cmd.append(session)
    return cmd, env


def client_version(name: str, cmd: list[str], env: dict[str, str]) -> str:
    if name in {"codex", "opencode", "claude"}:
        out = subprocess.check_output([cmd[0], "--version"], env=env, timeout=25, text=True).strip()
        return out.split()[0] if name == "claude" else out.split()[-1]
    pkg = {
        "gemini": "@google/gemini-cli",
        "dsh": "@deepseek-ai/dsh",
        "hop": "@hoplogic/hopjit",
    }.get(name, "@hoplogic/hopjit")
    return json.loads((RUNTIME / "node_modules" / pkg / "package.json").read_text())["version"]


def native_telemetry(name: str, home: Path, stdout_lines: list[str] | None = None) -> tuple[int | None, int]:
    """Return (native_event_count, native_compaction_count) from harness-native logs."""
    compactions = 0
    if name == "codex":
        paths = list(home.rglob("rollout-*.jsonl"))
        if not paths:
            return None, 0
        cnt = 0
        for p in paths:
            for line in p.read_text(errors="replace").splitlines():
                try:
                    obj = json.loads(line)
                    t = obj.get("type")
                    sub = (obj.get("payload") or {}).get("type") if isinstance(obj.get("payload"), dict) else None
                    if t == "turn_context" or (t == "event_msg" and sub in ("task_started", "item_completed", "task_complete")):
                        cnt += 1
                    if "compact" in str(t or "").lower() or "compact" in str(sub or "").lower():
                        compactions += 1
                except ValueError:
                    pass
        return cnt, compactions
    if name == "opencode":
        db = home / ".local/share/opencode/opencode.db"
        if db.is_file():
            with sqlite3.connect(f"file:{db}?mode=ro", uri=True) as con:
                cnt = con.execute(
                    "SELECT count(*) FROM part WHERE json_extract(data,'$.type') IN ('step-start','step-finish','tool')"
                ).fetchone()[0]
                compactions = con.execute(
                    "SELECT count(*) FROM part WHERE lower(data) LIKE '%compaction%' OR json_extract(data,'$.type')='compaction'"
                ).fetchone()[0]
                return cnt, compactions
        return None, 0
    if name == "gemini":
        rows = []
        for ln in (stdout_lines or []):
            try:
                rows.append(json.loads(ln))
            except ValueError:
                pass
        cnt = sum(1 for r in rows if isinstance(r, dict) and r.get("type") in ("tool_use", "tool_result", "result"))
        compactions = sum(1 for r in rows if isinstance(r, dict) and "compress" in str(r.get("type") or "").lower())
        return cnt, compactions
    if name == "dsh":
        rows = []
        for ln in (stdout_lines or []):
            try:
                rows.append(json.loads(ln))
            except ValueError:
                pass
        cnt = sum(1 for r in rows if isinstance(r, dict) and r.get("type"))
        compactions = sum(1 for r in rows if isinstance(r, dict) and "compact" in str(r.get("type") or "").lower())
        return cnt, compactions
    if name == "claude":
        rows = []
        for ln in (stdout_lines or []):
            try:
                rows.append(json.loads(ln))
            except ValueError:
                pass
        cnt = sum(1 for r in rows if isinstance(r, dict) and r.get("type") in ("assistant", "user", "result"))
        compactions = sum(
            1 for r in rows
            if isinstance(r, dict) and (
                "compact" in str(r.get("type") or "").lower()
                or "compact" in str(r.get("subtype") or "").lower()
            )
        )
        return cnt, compactions
    if name == "hop":
        logs = list(Path(".hoplog").rglob("main.yaml"))
        if not logs:
            return None, 0
        cnt = sum(p.read_text(errors="replace").count("stop_reason:") for p in logs)
        compactions = sum(p.read_text(errors="replace").lower().count("compact") for p in logs)
        return cnt, compactions
    return None, 0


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
    if name == "dsh":
        for r in reversed(rows):
            if r.get("type") in ("done", "result", "error", "turn.completed", "turn.failed"):
                return str(r.get("status") or r.get("reason") or r["type"])
        return "unknown"
    if name == "claude":
        for r in reversed(rows):
            if r.get("type") == "result":
                return str(r.get("subtype") or ("error" if r.get("is_error") else "success"))
        return "unknown"
    return str(meta.get("hop_failure") or meta.get("hop_status") or "unknown")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("client", choices=("codex", "opencode", "gemini", "dsh", "claude", "hop"), nargs="?")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--resume", metavar="SESSION")
    ap.add_argument("--turn", type=int, default=1)
    ap.add_argument("--total-turns", type=int, default=1)
    args = ap.parse_args()
    if args.check:
        names = [args.client] if args.client else ["codex", "opencode", "gemini", "dsh", "claude", "hop"]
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
    orig_path, meta = settings(name)
    home = Path("/home/agent")
    eff_path = _maybe_relax_config(name, orig_path, home)
    eff_path, policy_env, policy_mode = _apply_m03_policy_controls(name, eff_path, home, meta)
    _apply_m08_session_controls(args.turn, args.resume, meta)
    meta["effective_config"] = str(eff_path)
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0 or libc.inotify_add_watch(fd, os.fsencode(eff_path), 1) < 0:
        raise RuntimeError("Cannot observe configuration reads")
    cmd, env = configure(name, eff_path, home, args.resume, args.turn, args.total_turns, policy_mode=policy_mode)
    env.update(policy_env)
    meta["version"] = client_version(name, cmd, env)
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
        elif name == "dsh" and (row.get("sessionId") or row.get("session_id")):
            session = row.get("sessionId") or row.get("session_id")
        elif name == "claude" and row.get("session_id"):
            session = row["session_id"]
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
        ev_cnt, comp_cnt = native_telemetry(name, home, result.stdout.splitlines())
        meta["native_event_count"] = ev_cnt
        meta["native_compactions"] = comp_cnt
        meta["native_termination_reason"] = native_term_reason(name, home, result.stdout.splitlines(), meta)
    except (OSError, ValueError, sqlite3.Error):
        meta["native_event_count"] = None
        meta["native_compactions"] = 0
    if result.returncode != 0 and result.stderr:
        meta["stderr_tail"] = result.stderr[-400:]
    print("HOP_META " + json.dumps(meta), flush=True)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
