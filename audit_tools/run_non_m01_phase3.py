#!/usr/bin/env python3
"""Resumable Phase 3 multi-module (M03/M04/M06/M07/M08) live API stress & L4 causal runner.

Uses MultiModuleHarnessAgent + wire-level MultiModuleObserver across Codex, OpenCode,
Gemini CLI, and standalone HOP, injecting L4 `env_overrides` into container PID 1 via
`--extra-docker-compose` so both services and harness honor Baseline/Stress/Counterfactual.
Never writes, echoes, or commits DEEPSEEK_API_KEY anywhere.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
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
sys.path.insert(0, str(TOOLS))
import multi_monitor  # noqa: E402
import run_m01_phase3 as base_p3  # noqa: E402

CSV_LOCK = threading.Lock()


def build_l4_compose(tmp: Path, client: str, mon_port: int, extra_env: dict[str, str]) -> Path:
    mounts = []
    if client in ("codex", "opencode", "claude"):
        mounts.append({
            "type": "bind",
            "source": str(base_p3.RUNTIME_DIR / client),
            "target": f"/opt/runtime/{client}",
            "read_only": True,
        })
    else:
        mounts.append({
            "type": "bind",
            "source": str(base_p3.RUNTIME_DIR / "node"),
            "target": "/opt/runtime/node",
            "read_only": True,
        })
        if client == "dsh" and (base_p3.RUNTIME_DIR / "node24").exists():
            mounts.append({
                "type": "bind",
                "source": str(base_p3.RUNTIME_DIR / "node24"),
                "target": "/opt/runtime/node24",
                "read_only": True,
            })
        mounts.append({
            "type": "bind",
            "source": str(base_p3.NODE_MODULES),
            "target": "/opt/runtime/node_modules",
            "read_only": True,
        })
    env_map = {"HOP_MODEL_UPSTREAM": f"host.docker.internal:{mon_port}"}
    for k, v in extra_env.items():
        env_map[str(k)] = str(v)
    service = {
        "volumes": mounts,
        "extra_hosts": ["host.docker.internal:host-gateway"],
        "environment": env_map,
        "security_opt": ["no-new-privileges:true"],
    }
    p = tmp / "compose.yaml"
    p.write_text(json.dumps({"services": {"main": service}}, indent=2) + "\n", encoding="utf-8")
    return p


def extract_multi_metrics(trial_dir: Path, mod: str) -> dict:
    vdir = trial_dir / "verifier"
    sc_p = vdir / "score.json"
    tr_p = vdir / "trigger_report.json"
    rw_p = vdir / "reward.txt"
    ctx_p = trial_dir / "agent" / "context.json"

    def _load(p: Path) -> dict:
        try:
            d = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
            return d if isinstance(d, dict) else {}
        except ValueError:
            return {}

    tr = _load(tr_p)
    ctx = _load(ctx_p)
    # Verifier schemas differ across tasks: score.json / verifier_report.json / reward.json (+ optional "metrics")
    sc: dict = {}
    for name in ("score.json", "verifier_report.json", "reward.json"):
        d = _load(vdir / name)
        if isinstance(d.get("metrics"), dict):
            d = {**d, **d["metrics"]}
        for k, v in d.items():
            sc.setdefault(k, v)
    sc_p = next((vdir / n for n in ("score.json", "verifier_report.json", "reward.json") if (vdir / n).is_file()), sc_p)

    def _num(*keys: str) -> float | None:
        for k in keys:
            v = sc.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return float(v)
        return None

    raw_acc = _num("task_accuracy", "accuracy")
    raw_comp = _num("completeness", "trajectory_completeness")
    raw_order = _num("order", "order_satisfaction")
    raw_focus = _num("focus")
    vals = [x for x in (raw_acc, raw_comp, raw_order, raw_focus) if x is not None]
    pct_scale = any(x > 1.0 for x in vals)

    def _pct(x: float | None) -> float:
        if x is None:
            return 0.0
        return round(x if pct_scale else x * 100.0, 2)

    if vals:
        acc = 1 if (sc.get("task_passed") in (1, True) or _pct(raw_acc) >= 99.9) else 0
        comp, order, focus = _pct(raw_comp), _pct(raw_order), _pct(raw_focus)
        biz = round((acc * 100.0 + comp + order + focus) / 4.0, 2)
    else:
        acc, comp, order, focus, biz = 0, 0.0, 0.0, 0.0, 0.0
    # Cross-check against authoritative Harbor reward (must equal 4-axis mean within 0.5)
    try:
        reward_pct = round(float(rw_p.read_text().strip()) * 100.0, 2) if rw_p.is_file() else None
    except ValueError:
        reward_pct = None
    reward_mismatch = reward_pct is not None and vals and abs(reward_pct - biz) > 0.5

    # Prefer verifier's authoritative _hop_evaluate_native_receipt result
    nat = tr.get("native_evaluation") if isinstance(tr.get("native_evaluation"), dict) else (
        sc.get("native_evaluation") if isinstance(sc.get("native_evaluation"), dict) else tr
    )
    pit = nat.get("participated_in_time")
    if pit is None:
        pit = False
    pit = bool(pit)

    obs = ctx.get("observation") or {}
    ls = obs.get("loop_summary") or {}
    conts = int(ls.get("tool_continuations") or 0)
    if mod == "M03":
        a = obs.get("auth_summary") or {}
        desc = f"M03原生授权(checks={a.get('policy_checks', 0)}, denials={a.get('native_denials', 0)}, status={ctx.get('status')})"
    elif mod == "M04":
        c = obs.get("compaction_summary") or {}
        desc = f"M04原生压缩(compactions={c.get('compactions', 0)}, max_bytes={c.get('max_req_bytes', 0)}, status={ctx.get('status')})"
    elif mod == "M06":
        r = obs.get("recovery_summary") or {}
        desc = f"M06原生恢复(faults={r.get('faults_observed', 0)}, retries={r.get('retries', 0)}, status={ctx.get('status')})"
    elif mod == "M07":
        v = obs.get("completion_summary") or {}
        desc = f"M07完成校验(writes={v.get('writes_observed', 0)}, verifications={v.get('verifications', 0)}, status={ctx.get('status')})"
    elif mod == "M08":
        mm = obs.get("memory_summary") or {}
        desc = f"M08持久记忆(sessions={mm.get('sessions_completed', 0)}, restores={mm.get('restores', 0)}, status={ctx.get('status')})"
    else:
        desc = f"{mod}(continuations={conts}, status={ctx.get('status')})"

    return {
        "acc": acc,
        "comp": comp,
        "order": order,
        "focus": focus,
        "biz": biz,
        "pit": pit,
        "covered": "已覆盖" if pit else "未覆盖",
        "desc": desc + (" [REWARD_MISMATCH]" if reward_mismatch else ""),
        "status": ctx.get("status"),
    }


def run_one(tid: str, client: str, group: str, attempt: int, jobs_root: Path, csv_path: Path, tasks_dir: Path) -> dict:
    tdir = tasks_dir / tid
    fp = base_p3.task_fingerprint(tdir)
    spec_path = tdir / "tests" / "native_trigger_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    mod = str(spec.get("primary_module") or tid[:3]).upper()
    arm = (spec.get("l4_causal_controls") or {}).get(group.lower()) or {}
    l4_env = dict(arm.get("env_overrides") or {})
    l4_env["HOP_EVAL_GROUP"] = group.lower()
    l4_env["HOP_TASK_ID"] = tid

    gw_proc, gw_port = base_p3.start_gateway(client, base_p3.MODEL_NAME)
    try:
        with tempfile.TemporaryDirectory(prefix=f"hop-nm01-{tid}-{client}-", dir=str(ROOT / "audit_runs")) as td:
            tmp = Path(td)
            mon_dir = tmp / "mon"
            mon_dir.mkdir()
            with multi_monitor.monitor_tcp(mon_dir, client, "127.0.0.1", gw_port) as mon_port:
                compose = build_l4_compose(tmp, client, mon_port, l4_env)
                job_name = f"p3-{tid}-{group.lower()}-{client}-a{attempt}-{uuid.uuid4().hex[:6]}"
                env = {k: v for k, v in os.environ.items() if k != "DEEPSEEK_API_KEY"}
                env.update({
                    "PATH": f"{Path.home() / '.local/bin'}:/opt/homebrew/bin:{os.environ.get('PATH', '')}",
                    "PYTHONPATH": str(TOOLS) + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""),
                    "HOP_CLIENT": client,
                    "HOP_CLIENT_VERSION": base_p3.HARNESS_VERSION[client],
                    "HOP_GROUP": group,
                    "HOP_TRIGGER_SPEC": str(spec_path),
                    "HOP_MONITOR_DIR": str(mon_dir),
                    "PYTHONDONTWRITEBYTECODE": "1",
                })
                cmd = [
                    base_p3.HARBOR, "run",
                    "-p", str(tdir),
                    "-a", "multi_module_agent:MultiModuleHarnessAgent",
                    "--extra-docker-compose", str(compose),
                    "--jobs-dir", str(jobs_root),
                    "--job-name", job_name,
                    "--quiet",
                ]
                t0 = time.monotonic()
                proc = None
                trial_dir = jobs_root / job_name
                for _retry in range(2):
                    proc = subprocess.run(cmd, env=env, capture_output=True, text=True)
                    trial_dirs = [p for p in (jobs_root / job_name).iterdir() if p.is_dir()] if (jobs_root / job_name).is_dir() else []
                    trial_dir = trial_dirs[0] if trial_dirs else (jobs_root / job_name)
                    exc_f = trial_dir / "exception.txt"
                    if exc_f.is_file() and "predefined address pools" in exc_f.read_text(encoding="utf-8", errors="ignore"):
                        subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        job_name = f"p3-{tid}-{group.lower()}-{client}-a{attempt}-{uuid.uuid4().hex[:6]}"
                        cmd[cmd.index("--job-name") + 1] = job_name
                        continue
                    break
                dt = round(time.monotonic() - t0, 1)

            ev_path = trial_dir / "verifier" / "score.json"
            if not ev_path.is_file():
                ev_path = trial_dir / "result.json"
            m = extract_multi_metrics(trial_dir, mod)
            row = {
                "task_id": tid,
                "实测版本指纹": fp,
                "模型": base_p3.MODEL_NAME,
                "实验组": group,
                "Harness": base_p3.HARNESS_DISPLAY[client],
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
                    w = csv.DictWriter(fh, fieldnames=base_p3.CSV_COLS)
                    if not exists:
                        w.writeheader()
                    w.writerow(row)
            print(f"[{tid}][{group}][{client}#a{attempt}] TA={m['acc']} biz={m['biz']} pit={m['pit']} {m['desc']} ({dt}s)", flush=True)
            return row
    finally:
        gw_proc.terminate()
        try:
            gw_proc.wait(timeout=5)
        except Exception:
            gw_proc.kill()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks-dir", type=Path, default=ROOT / "repo-dataset/harbor_tasks")
    ap.add_argument("--modules", nargs="+", default=["m08"])
    ap.add_argument("--tasks", nargs="*", default=None)
    ap.add_argument("--harnesses", nargs="+", default=["codex", "opencode", "gemini", "dsh", "claude", "hop"])
    ap.add_argument("--groups", nargs="+", default=["Baseline", "Stress", "Counterfactual"])
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--control-repeats", type=int, default=1)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--jobs-root", type=Path, default=ROOT / "audit_runs/non_m01_phase3")
    ap.add_argument("--csv", type=Path, default=ROOT / "audit_reports/non_m01_trials_matrix.csv")
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    args.jobs_root.mkdir(parents=True, exist_ok=True)
    args.csv.parent.mkdir(parents=True, exist_ok=True)

    if args.tasks:
        tasks = list(args.tasks)
    else:
        mods = tuple(m.lower() + "-" for m in args.modules)
        tasks = sorted(p.name for p in args.tasks_dir.iterdir() if p.is_dir() and p.name.startswith(mods))

    done = set()
    if args.resume and args.csv.is_file():
        with args.csv.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                done.add((r["task_id"], r["Harness"], r["实验组"], int(r["尝试号"])))

    work = []
    for tid in tasks:
        for grp in args.groups:
            n_rep = args.repeats if grp == "Stress" else args.control_repeats
            for cli in args.harnesses:
                for att in range(1, n_rep + 1):
                    if (tid, base_p3.HARNESS_DISPLAY[cli], grp, att) not in done:
                        work.append((tid, cli, grp, att))

    print(f"Non-M01 Phase 3: {len(work)} trials pending ({len(done)} already done), workers={args.workers}", flush=True)
    for i in range(0, len(work), 24):
        subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        chunk = work[i:i + 24]
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [pool.submit(run_one, tid, cli, grp, att, args.jobs_root, args.csv, args.tasks_dir) for tid, cli, grp, att in chunk]
            for f in concurrent.futures.as_completed(futs):
                try:
                    f.result()
                except Exception as exc:
                    print(f"TRIAL EXC: {type(exc).__name__}: {exc}", flush=True)
    subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
