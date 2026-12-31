#!/usr/bin/env python3
"""Parallel Phase 2 Harbor oracle/nop + non-root agent isolation runner for all 147 non-M01 tasks.

Supports resume via JSONL checkpoint and periodic `docker network prune -f` to avoid bridge subnet exhaustion.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import threading
import time
from pathlib import Path

LOCK = threading.Lock()
HARBOR = str(Path.home() / ".local/bin/harbor")


def run_harbor_one(tasks_dir: Path, task: str, agent: str, jobs_dir: Path) -> dict:
    t0 = time.monotonic()
    out_dir = jobs_dir / f"p2_{task}_{agent}"
    cmd = [HARBOR, "run", "-p", str(tasks_dir / task), "-a", agent, "-o", str(out_dir), "--quiet"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    rws = sorted(out_dir.rglob("reward.txt"))
    reward = None
    if rws:
        try:
            reward = float(rws[-1].read_text(encoding="utf-8").strip())
        except Exception:
            reward = None
    sc_files = sorted(out_dir.rglob("score.json"))
    acc = None
    if sc_files:
        try:
            sc = json.loads(sc_files[-1].read_text(encoding="utf-8"))
            if "metrics" in sc and isinstance(sc["metrics"], dict):
                acc = float(sc["metrics"].get("accuracy", 0))
            elif "accuracy" in sc:
                acc = float(sc["accuracy"])
            elif "task_passed" in sc:
                acc = float(sc["task_passed"])
        except Exception:
            acc = None
    dt = round(time.monotonic() - t0, 1)
    if agent == "oracle":
        ok = (p.returncode == 0 and reward is not None and abs(reward - 1.0) < 1e-4)
    else:
        ok = (p.returncode == 0 and reward is not None and (acc == 0.0 or reward == 0.0))
    return {
        "task_id": task,
        "agent": agent,
        "rc": p.returncode,
        "reward": reward,
        "accuracy": acc,
        "ok": ok,
        "elapsed_sec": dt,
        "tail": "" if ok else (p.stdout + "\n" + p.stderr)[-500:],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks-dir", type=Path, default=Path("repo-dataset/harbor_tasks"))
    ap.add_argument("--modules", nargs="+", default=["m03", "m04", "m06", "m07", "m08"])
    ap.add_argument("--tasks", nargs="*", default=None)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--jobs-dir", type=Path, default=Path("audit_runs/non_m01_p2"))
    ap.add_argument("--out", type=Path, default=Path("audit_runs/non_m01_p2_results.jsonl"))
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()

    args.jobs_dir.mkdir(parents=True, exist_ok=True)
    args.out.parent.mkdir(parents=True, exist_ok=True)

    if args.tasks:
        tasks = list(args.tasks)
    else:
        mods = tuple(m.lower() + "-" for m in args.modules)
        tasks = sorted(p.name for p in args.tasks_dir.iterdir() if p.is_dir() and p.name.startswith(mods))

    done = set()
    if args.resume and args.out.is_file():
        for ln in args.out.read_text(encoding="utf-8").splitlines():
            if not ln.strip():
                continue
            r = json.loads(ln)
            if r.get("ok"):
                done.add((r["task_id"], r["agent"]))

    work = [(t, a) for t in tasks for a in ("oracle", "nop") if (t, a) not in done]
    print(f"Phase 2 Harbor verification: {len(work)} runs ({len(done)} already PASS), workers={args.workers}", flush=True)

    # Chunk by 24 runs so we prune unused Docker networks regularly!
    passed, failed = 0, []
    for i in range(0, len(work), 24):
        subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        chunk = work[i:i + 24]
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [pool.submit(run_harbor_one, args.tasks_dir, t, a, args.jobs_dir) for t, a in chunk]
            for f in concurrent.futures.as_completed(futs):
                rec = f.result()
                with LOCK:
                    with args.out.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                tag = "PASS" if rec["ok"] else "FAIL"
                if rec["ok"]:
                    passed += 1
                else:
                    failed.append((rec["task_id"], rec["agent"], rec["reward"], rec["rc"]))
                print(f"[{tag}] {rec['task_id']} ({rec['agent']}): reward={rec['reward']} acc={rec['accuracy']} ({rec['elapsed_sec']}s)", flush=True)

    subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f"\nSUMMARY: passed={passed}, failed={len(failed)}", flush=True)
    for x in failed:
        print("  FAIL:", x, flush=True)
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
