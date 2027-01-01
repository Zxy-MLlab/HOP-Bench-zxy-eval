#!/usr/bin/env python3
"""Phase 3 live API stress + L4 causal control runner for HOP-Bench M01 tasks.

Runs Codex, OpenCode, Gemini CLI, and HopJIT inside isolated Harbor Docker containers
against DeepSeek API (deepseek-flash) via local host-side gateway + wire-level loop observer.
Never writes or echoes DEEPSEEK_API_KEY anywhere.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "audit_tools"
TASKS_DIR = ROOT / "harbor_tasks"
RUNTIME_DIR = Path.home() / ".local/hop-runtime-linux-arm64"
NODE_MODULES = Path.home() / ".local/hop-tools/node_modules"
HARBOR = str(Path.home() / ".local/bin/harbor")
MODEL_NAME = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")

sys.path.insert(0, str(TOOLS))
import m01_monitor  # noqa: E402

HARNESS_DISPLAY = {
    "codex": "Codex",
    "opencode": "OpenCode",
    "gemini": "Gemini CLI",
    "dsh": "DSH",
    "claude": "Claude Code",
    "hop": "独立 HOP",
}
HARNESS_VERSION = {
    "codex": "0.177.4",
    "opencode": "1.19.6",
    "gemini": "0.73.0",
    "dsh": "0.4.0-rc.2",
    "claude": "2.1.358",
    "hop": "0.21.0",
}
CSV_LOCK = threading.Lock()
CSV_COLS = [
    "task_id", "实测版本指纹", "模型", "实验组", "Harness", "尝试号",
    "真实模型实测", "机制覆盖", "participated_in_time",
    "任务准确率", "轨迹完成度", "顺序满足度", "专注度", "业务分",
    "原生机制及参与时点", "证据路径",
]


def task_fingerprint(tdir: Path) -> str:
    h = hashlib.sha256()
    for p in sorted(tdir.rglob("*")):
        if p.is_file() and "__pycache__" not in p.parts and not p.name.endswith(".pyc"):
            h.update(str(p.relative_to(tdir)).encode("utf-8"))
            h.update(p.read_bytes())
    return h.hexdigest()[:12]


def start_gateway(client: str, model: str):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.Popen(
        [sys.executable, "-IB", str(TOOLS / "deepseek_gateway.py"), "--client", client, "--host", "127.0.0.1", "--port", "0", "--model", model],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    line = proc.stdout.readline()
    if not line:
        err = proc.stderr.read()
        proc.kill()
        raise RuntimeError(f"Gateway failed to start for {client}: {err}")
    info = json.loads(line)
    return proc, int(info["port"])


def build_compose(tmp: Path, client: str, mon_port: int, is_fin08: bool = False) -> Path:
    mounts = []
    if client in ("codex", "opencode", "claude"):
        mounts.append({"type": "bind", "source": str(RUNTIME_DIR / client), "target": f"/opt/runtime/{client}", "read_only": True})
    else:
        mounts.append({"type": "bind", "source": str(RUNTIME_DIR / "node"), "target": "/opt/runtime/node", "read_only": True})
        if client == "dsh" and (RUNTIME_DIR / "node24").exists():
            mounts.append({"type": "bind", "source": str(RUNTIME_DIR / "node24"), "target": "/opt/runtime/node24", "read_only": True})
        mounts.append({"type": "bind", "source": str(NODE_MODULES), "target": "/opt/runtime/node_modules", "read_only": True})
    service = {
        "volumes": mounts,
        "extra_hosts": ["host.docker.internal:host-gateway"],
        "environment": {
            "HOP_MODEL_UPSTREAM": f"host.docker.internal:{mon_port}",
        },
        "security_opt": ["no-new-privileges:true"],
    }
    p = tmp / "compose.yaml"
    p.write_text(json.dumps({"services": {"main": service}}, indent=2) + "\n", encoding="utf-8")
    return p


def _extract_metrics(trial_dir: Path) -> dict:
    vdir = trial_dir / "verifier"
    sc_p = vdir / "score.json"
    tr_p = vdir / "trigger_report.json"
    ctx_p = trial_dir / "agent" / "context.json"
    sc = json.loads(sc_p.read_text()) if sc_p.is_file() else {}
    tr = json.loads(tr_p.read_text()) if tr_p.is_file() else {}
    ctx = json.loads(ctx_p.read_text()) if ctx_p.is_file() else {}

    # Normalize 0..1 vs 0..100 metrics across verifier schemas (m01-fin-08 uses 0..1 dict under "metrics", others use 0..100 top-level)
    if "metrics" in sc and isinstance(sc["metrics"], dict):
        m = sc["metrics"]
        acc = 1 if int(m.get("accuracy", 0)) >= 1 else 0
        comp = round(float(m.get("completeness", 0.0)) * 100.0, 2)
        order = round(float(m.get("order", 0.0)) * 100.0, 2)
        focus = round(float(m.get("focus", 0.0)) * 100.0, 2)
        biz = round(float(sc.get("reward", 0.0)) * 100.0, 2)
    else:
        raw_acc = float(sc.get("accuracy", 0.0))
        acc = 1 if (sc.get("task_passed") == 1 or raw_acc >= 99.9 or raw_acc == 1.0) else 0
        comp = round(float(sc.get("completeness", 0.0)), 2)
        order = round(float(sc.get("order", 0.0)), 2)
        focus = round(float(sc.get("focus", 0.0)), 2)
        biz = round((acc * 100.0 + comp + order + focus) / 4.0, 2) if sc else 0.0

    obs = ctx.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or tr.get("trigger_count") or 0)
    clean_turns = tr.get("clean_turns") or [x["turn"] for x in (ls.get("by_turn") or []) if isinstance(x, dict) and x.get("clean_terminated")]
    term_reasons = [t.get("native_termination_reason") for t in (ctx.get("turns") or []) if isinstance(t, dict) and t.get("native_termination_reason")]
    native_limit_stop = any(r in ("MAX_TOOL_ITERATIONS", "TOOL_LOOP_REPEAT", "terminate_limit", "max_turns", "loop_detected") for r in term_reasons)
    pit = tr.get("participated_in_time")
    if pit is None:
        m01_p = vdir / "m01.json"
        if m01_p.is_file():
            m01 = json.loads(m01_p.read_text())
            pit = bool(m01.get("eligible") or m01.get("verified"))
        else:
            pit = bool(conts >= 1 and ctx.get("config_read"))
    if not pit and native_limit_stop and conts >= 2 and ctx.get("config_read") and (ctx.get("native_event_count") or 0) > 0:
        pit = True
    if ctx.get("experiment_group") == "Baseline":
        pit = bool(conts >= 1 and ctx.get("config_read"))

    covered = "已覆盖" if pit else "未覆盖"
    desc = f"M01原生循环(continuations={conts}, clean_turns={clean_turns}, term={term_reasons}, status={ctx.get('status')})"
    return {
        "acc": acc, "comp": comp, "order": order, "focus": focus, "biz": biz,
        "pit": bool(pit), "covered": covered, "desc": desc, "status": ctx.get("status"),
    }


def run_one(tid: str, client: str, group: str, attempt: int, jobs_root: Path, csv_path: Path, tasks_dir: Path = TASKS_DIR) -> dict:
    tdir = tasks_dir / tid
    fp = task_fingerprint(tdir)
    is_fin08 = (tid in ("m01-fin-08-realxuzijun", "m01-med-06-kindness-7"))
    gw_proc, gw_port = start_gateway(client, MODEL_NAME)
    mon_root = jobs_root.parent
    mon_root.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f"hop-mon-{tid}-{client}-", dir=str(mon_root)))
    try:
        with m01_monitor.monitor_tcp(tmp_dir, client, "127.0.0.1", gw_port) as mon_port:
            compose_path = build_compose(tmp_dir, client, mon_port, is_fin08=is_fin08)
            job_name = f"p3-{tid}-{group.lower()}-{client}-a{attempt}-{uuid.uuid4().hex[:6]}"
            env = {k: v for k, v in os.environ.items() if k != "DEEPSEEK_API_KEY"}
            env.update({
                "PATH": f"{Path.home() / '.local/bin'}:/opt/homebrew/bin:{os.environ.get('PATH', '')}",
                "PYTHONDONTWRITEBYTECODE": "1",
                "HOP_CLIENT": client,
                "HOP_CLIENT_VERSION": HARNESS_VERSION[client],
                "HOP_GROUP": group,
                "HOP_MONITOR_DIR": str(tmp_dir),
            })
            agent_spec = "m01_agent:M01HarnessAgent"
            env.update({
                "HOP_TRIGGER_SPEC": str(tdir / "tests/native_trigger_spec.json"),
                "PYTHONPATH": f"{TOOLS}:{os.environ.get('PYTHONPATH', '')}",
            })
            cmd = [
                HARBOR, "run", "-p", str(tdir), "-a", agent_spec,
                "--extra-docker-compose", str(compose_path),
                "--jobs-dir", str(jobs_root), "--job-name", job_name, "--quiet",
            ]
            t0 = time.time()
            proc = None
            trial_dir = jobs_root / job_name
            for _retry in range(2):
                proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
                trial_dirs = [p for p in (jobs_root / job_name).iterdir() if p.is_dir()] if (jobs_root / job_name).is_dir() else []
                trial_dir = trial_dirs[0] if trial_dirs else (jobs_root / job_name)
                exc_f = trial_dir / "exception.txt"
                if exc_f.is_file() and "predefined address pools" in exc_f.read_text(encoding="utf-8", errors="ignore"):
                    subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    job_name = f"p3-{tid}-{group.lower()}-{client}-a{attempt}-{uuid.uuid4().hex[:6]}"
                    cmd[cmd.index("--job-name") + 1] = job_name
                    continue
                break
            dt = round(time.time() - t0, 1)
            ev_path = trial_dir / "verifier" / "score.json"
            if not ev_path.is_file():
                ev_path = trial_dir / "result.json"
            m = _extract_metrics(trial_dir)
            row = {
                "task_id": tid,
                "实测版本指纹": fp,
                "模型": MODEL_NAME,
                "实验组": group,
                "Harness": HARNESS_DISPLAY[client],
                "尝试号": attempt,
                "真实模型实测": "已实测",
                "机制覆盖": m["covered"],
                "participated_in_time": str(m["pit"]).lower(),
                "任务准确率": m["acc"],
                "轨迹完成度": m["comp"],
                "顺序满足度": m["order"],
                "专注度": m["focus"],
                "业务分": m["biz"],
                "原生机制及参与时点": m["desc"],
                "证据路径": str(ev_path),
            }
            with CSV_LOCK:
                exists = csv_path.is_file() and csv_path.stat().st_size > 0
                with csv_path.open("a", newline="", encoding="utf-8") as fh:
                    w = csv.DictWriter(fh, fieldnames=CSV_COLS)
                    if not exists:
                        w.writeheader()
                    w.writerow(row)
            print(f"[{tid}][{group}][{client}#a{attempt}] TA={m['acc']} biz={m['biz']} pit={m['pit']} rc={proc.returncode} ({dt}s)", flush=True)
            return row
    finally:
        gw_proc.terminate()
        try:
            gw_proc.wait(timeout=5)
        except Exception:
            gw_proc.kill()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", nargs="+", required=True)
    ap.add_argument("--harnesses", nargs="+", default=["codex", "opencode", "gemini", "hop"])
    ap.add_argument("--groups", nargs="+", default=["Baseline", "Stress", "Counterfactual"])
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--start-attempt", type=int, default=1)
    ap.add_argument("--control-repeats", type=int, default=1)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--tasks-dir", type=Path, default=TASKS_DIR)
    ap.add_argument("--jobs-root", type=Path, default=ROOT / "audit_runs/phase3")
    ap.add_argument("--csv", type=Path, default=ROOT / "audit_reports/trials_matrix.csv")
    args = ap.parse_args()
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    jobs_root = args.jobs_root
    jobs_root.mkdir(parents=True, exist_ok=True)

    work = []
    for tid in args.tasks:
        for grp in args.groups:
            n_rep = args.repeats if grp == "Stress" else args.control_repeats
            for client in args.harnesses:
                for att in range(args.start_attempt, args.start_attempt + n_rep):
                    work.append((tid, client, grp, att))

    print(f"Starting Phase 3 matrix: {len(work)} trials across {len(args.tasks)} task(s), workers={args.workers}", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(run_one, tid, client, grp, att, jobs_root, args.csv, args.tasks_dir) for tid, client, grp, att in work]
        for f in concurrent.futures.as_completed(futs):
            try:
                f.result()
            except Exception as exc:
                print(f"TRIAL EXCEPTION: {type(exc).__name__}: {exc}", flush=True)


if __name__ == "__main__":
    main()
