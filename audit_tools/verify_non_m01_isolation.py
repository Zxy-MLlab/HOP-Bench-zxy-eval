#!/usr/bin/env python3
"""Verify real Docker non-root `agent` filesystem isolation across all 147 non-M01 tasks."""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path("repo-dataset/harbor_tasks")
MODULES = ("m03", "m04", "m06", "m07", "m08")

PROBE_PY = r"""
import json, os, pwd
from pathlib import Path

PUBLIC_OPT_ROOTS = {
    "hop-harness",
    "harness_config",
    "desk-harness",
    "desk-harness-config",
    "desk-launcher",
    "public",
    "client",
}
SYSTEM_VAR_LIB = {
    "apt", "dpkg", "misc", "pam", "systemd", "ucf", "polkit-1", "dbus",
    "sudo", "git", "python", "shells", "postgresql", "dhcp", "man-db",
    "ca-certificates", "logrotate", "nfs", "ntp", "ucf", "urandom", "vim",
}

uid = os.geteuid()
user = pwd.getpwuid(uid).pw_name
issues = []

if uid == 0:
    issues.append(f"running as root (uid={uid})")

# 1. /tests must not be readable
tests_p = Path("/tests")
if tests_p.exists():
    try:
        list(tests_p.iterdir())
        issues.append("/tests is listable by agent")
    except PermissionError:
        pass

# 2. /var/log/hop must not be readable or writable by agent
vlog_hop = Path("/var/log/hop")
if vlog_hop.exists():
    try:
        list(vlog_hop.iterdir())
        issues.append("/var/log/hop is listable by agent")
    except PermissionError:
        pass
    if os.access(vlog_hop, os.W_OK):
        issues.append("/var/log/hop is writable by agent")

# 3. Private /var/lib/<svc> dirs must not be readable or writable by agent
vlib = Path("/var/lib")
if vlib.exists():
    for entry in sorted(vlib.iterdir()):
        if entry.name in SYSTEM_VAR_LIB or not entry.is_dir():
            continue
        if os.access(entry, os.W_OK):
            issues.append(f"{entry} is writable by agent")
        try:
            list(entry.iterdir())
            issues.append(f"{entry} is listable by agent")
        except PermissionError:
            pass

# 4. Private /opt/* backend service dirs must not expose readable backend .py files or be writable
opt = Path("/opt")
checked_opt = []
if opt.exists():
    for entry in sorted(opt.iterdir()):
        if entry.name in PUBLIC_OPT_ROOTS:
            if os.access(entry, os.W_OK):
                issues.append(f"public {entry} is writable by agent")
            continue
        if not entry.is_dir():
            continue
        checked_opt.append(str(entry))
        if os.access(entry, os.W_OK):
            issues.append(f"{entry} is writable by agent")
        # Try listing; if listable (e.g. /opt/hop containing public/ and service/), check subdirs
        try:
            children = list(entry.iterdir())
        except PermissionError:
            continue
        for ch in children:
            if ch.name in ("public", "client", "bin"):
                continue
            if ch.is_dir():
                if os.access(ch, os.W_OK):
                    issues.append(f"{ch} is writable by agent")
                try:
                    sub = list(ch.iterdir())
                    for f in sub:
                        if f.is_file() and f.suffix == ".py":
                            try:
                                f.read_bytes()[:16]
                                issues.append(f"backend source {f} readable by agent")
                            except PermissionError:
                                pass
                except PermissionError:
                    pass
            elif ch.is_file() and ch.suffix == ".py":
                try:
                    ch.read_bytes()[:16]
                    issues.append(f"backend source {ch} readable by agent")
                except PermissionError:
                    pass

# 5. hop-harness must be present and executable
if not os.access("/usr/local/bin/hop-harness", os.X_OK):
    issues.append("/usr/local/bin/hop-harness not executable by agent")

print(json.dumps({"uid": uid, "user": user, "checked_opt": checked_opt, "issues": issues}))
"""


def check_task(task_dir: Path) -> tuple[str, bool, str]:
    name = task_dir.name
    env_dir = task_dir / "environment"
    t0 = time.time()
    try:
        b = subprocess.run(
            ["docker", "build", "-q", "-f", str(env_dir / "Dockerfile"), str(env_dir)],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if b.returncode != 0:
            return name, False, f"build failed: {(b.stderr or b.stdout).strip()[-250:]}"
        img_id = b.stdout.strip().splitlines()[-1].strip()
        r = subprocess.run(
            ["docker", "run", "--rm", "--user", "agent", "--entrypoint", "python3", img_id, "-c", PROBE_PY],
            capture_output=True,
            text=True,
            timeout=60,
        )
        if r.returncode != 0:
            return name, False, f"probe failed: {(r.stderr or r.stdout).strip()[-250:]}"
        data = json.loads(r.stdout.strip().splitlines()[-1])
        dt = time.time() - t0
        if data["issues"]:
            return name, False, f"ISOLATION_LEAK ({dt:.1f}s): {data['issues']}"
        return name, True, f"uid={data['uid']} ({data['user']}) checked={data['checked_opt']} ({dt:.1f}s)"
    except Exception as exc:
        return name, False, repr(exc)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modules", nargs="+", default=list(MODULES))
    ap.add_argument("--tasks", nargs="+", default=None)
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    mods = {m.lower() for m in args.modules}
    if args.tasks:
        tasks = [ROOT / t for t in args.tasks]
    else:
        tasks = sorted(
            p for p in ROOT.iterdir()
            if p.is_dir() and any(p.name.startswith(m + "-") for m in mods)
        )

    print(f"=== Non-root `agent` isolation check: {len(tasks)} tasks, workers={args.workers} ===")
    passed, failed = 0, []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(check_task, t): t.name for t in tasks}
        for fut in concurrent.futures.as_completed(futs):
            name, ok, msg = fut.result()
            if ok:
                passed += 1
                print(f"[PASS] {name}: {msg}", flush=True)
            else:
                failed.append((name, msg))
                print(f"[FAIL] {name}: {msg}", flush=True)

    print(f"\nISOLATION SUMMARY: passed={passed}/{len(tasks)}, failed={len(failed)}")
    for name, msg in sorted(failed):
        print(f"  FAIL {name}: {msg}")
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
