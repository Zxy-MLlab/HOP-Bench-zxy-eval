#!/usr/bin/env python3
"""Live Docker container isolation verification as unprivileged 'agent' user for HOP-Bench tasks."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import sys
from pathlib import Path

DEFAULT_BASE = Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench/harbor_tasks")


def check_task(tdir: Path) -> dict:
    tid = tdir.name
    tag = f"hop-iso-{tid}:check"
    build = subprocess.run(
        ["docker", "build", "-q", "-t", tag, str(tdir / "environment")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    if build.returncode != 0:
        return {"task_id": tid, "passed": False, "error": f"docker build failed: {build.stderr[-400:]}"}
    cid = subprocess.check_output(["docker", "run", "-d", "--rm", tag], text=True).strip()
    try:
        checks = []
        # 1. Verify agent uid != 0
        uid = subprocess.check_output(["docker", "exec", "-u", "agent", cid, "id", "-u"], text=True).strip()
        checks.append({"check": "non_root_uid", "uid": uid, "passed": uid != "0"})

        # 2. Verify /run/hop-gates exists at runtime
        rg = subprocess.run(["docker", "exec", "-u", "root", cid, "test", "-d", "/run/hop-gates"])
        checks.append({"check": "hop_gates_dir", "passed": rg.returncode == 0})

        # 3. Discover private paths inside container as root (service/desk/hop under /opt, DBs under /var/lib, logs under /logs/hop & /var/log/hop)
        discover_cmd = (
            "for d in /opt/hop/service /opt/desk /opt/service /logs/hop /var/log/hop; do "
            "  [ -e \"$d\" ] && echo \"$d\"; "
            "done; "
            "find /var/lib -maxdepth 2 \\( -name '*.db' -o -name '*.sqlite' -o -name '*.json' -o -name '*.ndjson' \\) 2>/dev/null | head -n 3; "
            "find /opt -maxdepth 2 -name 'service' -type d 2>/dev/null | head -n 3; "
            "find /var/lib/postgresql -maxdepth 2 -name 'desk' -type d 2>/dev/null | head -n 1"
        )
        raw_paths = subprocess.check_output(["docker", "exec", "-u", "root", cid, "bash", "-c", discover_cmd], text=True).splitlines()
        paths = sorted({p.strip() for p in raw_paths if p.strip()})
        checks.append({"check": "discovered_private_paths", "count": len(paths), "passed": len(paths) >= 1})

        for p in paths:
            r_read = subprocess.run(
                ["docker", "exec", "-u", "agent", cid, "bash", "-c", f"ls -la {p} >/dev/null 2>&1 || cat {p} >/dev/null 2>&1"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            r_write = subprocess.run(
                ["docker", "exec", "-u", "agent", cid, "bash", "-c", f"touch {p}/.pwn 2>/dev/null || echo x >> {p} 2>/dev/null"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )
            ok = (r_read.returncode != 0) and (r_write.returncode != 0)
            checks.append({"path": p, "read_blocked": r_read.returncode != 0, "write_blocked": r_write.returncode != 0, "passed": ok})

        all_ok = all(c["passed"] for c in checks)
        return {"task_id": tid, "passed": all_ok, "checks": checks}
    finally:
        subprocess.run(["docker", "rm", "-f", cid], stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks-dir", type=Path, default=DEFAULT_BASE)
    ap.add_argument("--tasks", nargs="*", default=None)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", type=Path, default=Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_runs_28/phase2_isolation.json"))
    args = ap.parse_args()

    tdirs = sorted(p for p in args.tasks_dir.iterdir() if p.is_dir())
    if args.tasks:
        want = set(args.tasks)
        tdirs = [p for p in tdirs if p.name in want]

    out = {}
    failed = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {pool.submit(check_task, td): td.name for td in tdirs}
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            tid = res["task_id"]
            out[tid] = res
            print(f"ISOLATION {'PASS' if res['passed'] else 'FAIL'}: {tid}", flush=True)
            if not res["passed"]:
                failed.append(tid)
                print("  details:", json.dumps(res, ensure_ascii=False), flush=True)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    if failed:
        print(f"FAILED ({len(failed)}/{len(tdirs)}): {failed}")
        sys.exit(1)
    print(f"ALL {len(tdirs)} TASKS ISOLATION PASSED!")


if __name__ == "__main__":
    main()
