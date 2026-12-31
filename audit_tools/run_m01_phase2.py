#!/usr/bin/env python3
"""Phase 2 Harbor Oracle + NOP controlled verification runner across all tasks."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

HARBOR = str(Path.home() / ".local/bin/harbor")


def run_trial(tdir: Path, agent: str, jobs_root: Path) -> dict:
    tid = tdir.name
    job_name = f"p2-{tid}-{agent}-{uuid.uuid4().hex[:6]}"
    env = {k: v for k, v in os.environ.items() if k != "DEEPSEEK_API_KEY"}
    env["PATH"] = f"{Path.home() / '.local/bin'}:/opt/homebrew/bin:{os.environ.get('PATH', '')}"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    cmd = [HARBOR, "run", "-p", str(tdir), "-a", agent, "--jobs-dir", str(jobs_root), "--job-name", job_name, "--quiet"]
    t0 = time.time()
    proc = subprocess.run(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    dt = round(time.time() - t0, 1)
    jdir = jobs_root / job_name
    trial_dirs = [p for p in jdir.iterdir() if p.is_dir()] if jdir.is_dir() else []
    reward = None
    exc = None
    if trial_dirs:
        res_p = trial_dirs[0] / "result.json"
        if res_p.is_file():
            res = json.loads(res_p.read_text(encoding="utf-8"))
            exc = res.get("exception_info")
            vr = res.get("verifier_result") or {}
            rw = vr.get("rewards") or {}
            reward = rw.get("reward")
        rw_txt = trial_dirs[0] / "verifier" / "reward.txt"
        if reward is None and rw_txt.is_file():
            try:
                reward = float(rw_txt.read_text(encoding="utf-8").strip())
            except Exception:
                pass
    ok = (exc is None) and ((agent == "oracle" and reward == 1.0) or (agent == "nop" and reward == 0.0))
    return {
        "task_id": tid,
        "agent": agent,
        "ok": ok,
        "reward": reward,
        "exc": str(exc)[:300] if exc else None,
        "rc": proc.returncode,
        "dt": dt,
        "job_dir": str(jdir),
        "tail": (proc.stdout or "")[-400:] if not ok else "",
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks-dir", type=Path, required=True)
    ap.add_argument("--tasks", nargs="*", default=None)
    ap.add_argument("--agents", nargs="+", default=["oracle", "nop"])
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--jobs-root", type=Path, default=Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_runs_28/phase2"))
    ap.add_argument("--out", type=Path, default=Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_runs_28/phase2_harbor.json"))
    args = ap.parse_args()

    args.jobs_root.mkdir(parents=True, exist_ok=True)
    tdirs = sorted(p for p in args.tasks_dir.iterdir() if p.is_dir())
    if args.tasks:
        want = set(args.tasks)
        tdirs = [p for p in tdirs if p.name in want]

    work = [(td, ag) for td in tdirs for ag in args.agents]
    print(f"Starting Phase 2 Harbor verification: {len(work)} trials ({len(tdirs)} tasks x {args.agents}), workers={args.workers}", flush=True)
    results = []
    failed = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = [pool.submit(run_trial, td, ag, args.jobs_root) for td, ag in work]
        for fut in concurrent.futures.as_completed(futs):
            r = fut.result()
            results.append(r)
            tag = "PASS" if r["ok"] else "FAIL"
            print(f"[{tag}] {r['task_id']} ({r['agent']}): reward={r['reward']} exc={bool(r['exc'])} ({r['dt']}s)", flush=True)
            if not r["ok"]:
                failed.append(r)
                if r["exc"]:
                    print(f"  exc: {r['exc']}", flush=True)
                elif r["tail"]:
                    print(f"  tail: {r['tail']}", flush=True)

    results.sort(key=lambda x: (x["task_id"], x["agent"]))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if failed:
        print(f"PHASE 2 FAILED: {len(failed)}/{len(work)} trials failed!")
        sys.exit(1)
    print(f"ALL {len(work)} PHASE 2 HARBOR TRIALS PASSED!")


if __name__ == "__main__":
    main()

