#!/usr/bin/env python3
"""Unified 180-task x 4-Harness live DeepSeek-Flash screening & 150-task curation pipeline.

Supports all 6 modules (M01 via M01HarnessAgent + m01_monitor; M03/M04/M06/M07/M08 via
MultiModuleHarnessAgent + multi_monitor). Crash-resumable, auto-prunes Docker networks,
loads DEEPSEEK_API_KEY from env or macOS Keychain without ever logging/writing secrets,
and automatically generates `audit_reports/screening_180_to_150.md` + `keep_150_drop_30.json`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench")
TOOLS = ROOT / "audit_tools"
sys.path.insert(0, str(TOOLS))

import m01_monitor  # noqa: E402
import multi_monitor  # noqa: E402
import run_m01_phase3 as m01_p3  # noqa: E402
import run_non_m01_phase3 as nm01_p3  # noqa: E402

CSV_LOCK = threading.Lock()
HARNESSES = ("codex", "opencode", "gemini", "hop")
TARGET_KEEP_QUOTAS = {"M01": 26, "M03": 25, "M04": 28, "M06": 25, "M07": 26, "M08": 20}


def ensure_api_key_in_env() -> None:
    if os.environ.get("DEEPSEEK_API_KEY", "").strip():
        return
    out = subprocess.check_output(
        ["security", "find-generic-password", "-s", "hop-deepseek-api", "-w"],
        text=True,
    ).strip()
    if not out:
        raise RuntimeError("DEEPSEEK_API_KEY not found in env or macOS Keychain (hop-deepseek-api)")
    os.environ["DEEPSEEK_API_KEY"] = out


def run_one(tid: str, client: str, jobs_root: Path, csv_path: Path, tasks_dir: Path, timeout_s: int = 480) -> dict:
    tdir = tasks_dir / tid
    fp = m01_p3.task_fingerprint(tdir)
    spec_path = tdir / "tests" / "native_trigger_spec.json"
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    mod = str(spec.get("primary_module") or tid[:3]).upper()
    is_m01 = (mod == "M01")

    l4_env: dict[str, str] = {"HOP_EVAL_GROUP": "stress", "HOP_TASK_ID": tid}
    if not is_m01:
        arm = (spec.get("l4_causal_controls") or {}).get("stress") or {}
        for k, v in (arm.get("env_overrides") or {}).items():
            l4_env[str(k)] = str(v)

    gw_proc, gw_port = m01_p3.start_gateway(client, m01_p3.MODEL_NAME)
    try:
        with tempfile.TemporaryDirectory(prefix=f"hop-s180-{tid[:14]}-{client}-", dir=str(ROOT / "audit_runs")) as td:
            tmp = Path(td)
            mon_dir = tmp / "mon"
            mon_dir.mkdir()
            mon_ctx = (
                m01_monitor.monitor_tcp(mon_dir, client, "127.0.0.1", gw_port)
                if is_m01
                else multi_monitor.monitor_tcp(mon_dir, client, "127.0.0.1", gw_port)
            )
            with mon_ctx as mon_port:
                compose = nm01_p3.build_l4_compose(tmp, client, mon_port, l4_env)
                job_name = f"s180-{tid}-{client}-{uuid.uuid4().hex[:6]}"
                env = {k: v for k, v in os.environ.items() if k != "DEEPSEEK_API_KEY"}
                env.update({
                    "PATH": f"{Path.home() / '.local/bin'}:/opt/homebrew/bin:{os.environ.get('PATH', '')}",
                    "PYTHONPATH": str(TOOLS) + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""),
                    "HOP_CLIENT": client,
                    "HOP_CLIENT_VERSION": m01_p3.HARNESS_VERSION[client],
                    "HOP_GROUP": "Stress",
                    "HOP_TRIGGER_SPEC": str(spec_path),
                    "HOP_MONITOR_DIR": str(mon_dir),
                    "PYTHONDONTWRITEBYTECODE": "1",
                })
                agent_spec = "m01_agent:M01HarnessAgent" if is_m01 else "multi_module_agent:MultiModuleHarnessAgent"
                cmd = [
                    m01_p3.HARBOR, "run",
                    "-p", str(tdir),
                    "-a", agent_spec,
                    "--extra-docker-compose", str(compose),
                    "--jobs-dir", str(jobs_root),
                    "--job-name", job_name,
                    "--quiet",
                ]
                t0 = time.monotonic()
                rc = -1
                trial_dir = jobs_root / job_name
                timed_out = False
                for _retry in range(2):
                    try:
                        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_s)
                        rc = proc.returncode
                    except subprocess.TimeoutExpired:
                        timed_out = True
                        rc = 124
                        break
                    trial_dirs = [p for p in (jobs_root / job_name).iterdir() if p.is_dir()] if (jobs_root / job_name).is_dir() else []
                    trial_dir = trial_dirs[0] if trial_dirs else (jobs_root / job_name)
                    exc_f = trial_dir / "exception.txt"
                    if exc_f.is_file() and "predefined address pools" in exc_f.read_text(encoding="utf-8", errors="ignore"):
                        subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        job_name = f"s180-{tid}-{client}-{uuid.uuid4().hex[:6]}"
                        cmd[cmd.index("--job-name") + 1] = job_name
                        continue
                    break
                dt = round(time.monotonic() - t0, 1)

            ev_path = next(
                (trial_dir / "verifier" / fn for fn in ("score.json", "verifier_report.json", "reward.json") if (trial_dir / "verifier" / fn).is_file()),
                trial_dir / "result.json",
            )
            m = m01_p3._extract_metrics(trial_dir) if is_m01 else nm01_p3.extract_multi_metrics(trial_dir, mod)
            if timed_out:
                m["desc"] = f"{m['desc']} [TIMEOUT_{timeout_s}s]"
            row = {
                "task_id": tid,
                "实测版本指纹": fp,
                "模型": m01_p3.MODEL_NAME,
                "实验组": "Stress",
                "Harness": m01_p3.HARNESS_DISPLAY[client],
                "尝试号": 1,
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
                    w = csv.DictWriter(fh, fieldnames=m01_p3.CSV_COLS)
                    if not exists:
                        w.writeheader()
                    w.writerow(row)
            print(f"[{tid}][{client}] TA={m['acc']} biz={m['biz']} pit={m['pit']} rc={rc} ({dt}s)", flush=True)
            return row
    finally:
        gw_proc.terminate()
        try:
            gw_proc.wait(timeout=5)
        except Exception:
            gw_proc.kill()


def analyze_and_curate(csv_path: Path, tasks_dir: Path, report_md: Path, plan_json: Path) -> None:
    all_tasks = sorted(p.name for p in tasks_dir.iterdir() if p.is_dir() and (p / "task.toml").exists())
    by_task: dict[str, dict[str, dict]] = defaultdict(dict)
    if csv_path.is_file():
        with csv_path.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                by_task[r["task_id"]][r["Harness"]] = r

    scored: dict[str, list[dict]] = defaultdict(list)
    for tid in all_tasks:
        mod = tid.split("-")[0].upper()
        dom = tid.split("-")[1].lower()
        hmap = by_task.get(tid, {})
        h_names = ["Codex", "OpenCode", "Gemini CLI", "独立 HOP"]
        biz_vals = [float(hmap[h]["业务分"]) for h in h_names if h in hmap]
        ta_vals = [int(float(hmap[h]["任务准确率"])) for h in h_names if h in hmap]
        pit_vals = [str(hmap[h]["participated_in_time"]).lower() == "true" for h in h_names if h in hmap]
        non_hop_biz = [float(hmap[h]["业务分"]) for h in ("Codex", "OpenCode", "Gemini CLI") if h in hmap]
        non_hop_ta = [int(float(hmap[h]["任务准确率"])) for h in ("Codex", "OpenCode", "Gemini CLI") if h in hmap]

        mean_biz = round(statistics.mean(biz_vals), 2) if biz_vals else 0.0
        mean_ta = round(statistics.mean(ta_vals) * 100.0, 1) if ta_vals else 0.0
        pit_rate = round(sum(pit_vals) / len(pit_vals), 2) if pit_vals else 0.0
        spread_all = round(max(biz_vals) - min(biz_vals), 2) if len(biz_vals) >= 2 else 0.0
        spread_3 = round(max(non_hop_biz) - min(non_hop_biz), 2) if len(non_hop_biz) >= 2 else 0.0
        ta_diff_all = 1 if (ta_vals and 0 < sum(ta_vals) < len(ta_vals)) else 0
        ta_diff_3 = 1 if (non_hop_ta and 0 < sum(non_hop_ta) < len(non_hop_ta)) else 0
        all_ceiling = (len(ta_vals) == 4 and all(t == 1 for t in ta_vals) and min(biz_vals) >= 95.0)
        all_zero = (len(biz_vals) == 4 and max(biz_vals) <= 5.0)
        timeouts = sum(1 for h in h_names if h in hmap and "TIMEOUT" in hmap[h].get("原生机制及参与时点", ""))

        # Quality score (higher = better to KEEP; lower = better candidate to DROP)
        # Priorities:
        # 1. Native trigger participation (pit_rate): strong weight (+40)
        # 2. Real differentiation among Codex/OpenCode/Gemini CLI (ta_diff_3 + spread_3) and across all 4 (ta_diff_all + spread_all)
        # 3. Avoid 100% ceiling (-35) and broken all-zero (-45) and timeouts (-15 each)
        # 4. Prefer non-ceiling difficulty (mean_biz in 30..88 gets bonus)
        q = 0.0
        q += 45.0 * pit_rate
        q += 20.0 * ta_diff_3 + 10.0 * ta_diff_all
        q += min(25.0, spread_3 * 0.6) + min(15.0, spread_all * 0.25)
        if 25.0 <= mean_biz <= 88.0:
            q += 12.0
        elif mean_biz > 95.0:
            q -= 20.0
        if all_ceiling:
            q -= 35.0
        if non_hop_biz and len(non_hop_biz) == 3 and min(non_hop_biz) >= 98.0:
            q -= 18.0
        if all_zero:
            q -= 80.0
        q -= 15.0 * timeouts
        # Mild domain-balance nudge on M01 (fin has 15 vs med 8, sec 10)
        if mod == "M01" and dom == "fin":
            q -= 6.0

        reasons = []
        if pit_rate < 0.5:
            reasons.append(f"未充分触发原生机制(pit={pit_rate:.0%})")
        if all_ceiling:
            reasons.append(f"4端全高分无压测天花板(均分{mean_biz:.1f},极差{spread_all:.1f})")
        elif spread_all < 8.0 and ta_diff_all == 0:
            reasons.append(f"端间区分度弱(极差{spread_all:.1f},TA无分化)")
        if all_zero:
            reasons.append("4端全0异常/过难")
        if timeouts:
            reasons.append(f"超时{timeouts}次")
        if not reasons:
            reasons.append(f"模块配额末位淘汰(区分度/触发综合靠后,score={q:.1f})")

        scored[mod].append({
            "task_id": tid,
            "module": mod,
            "domain": dom,
            "quality_score": round(q, 2),
            "pit_rate": pit_rate,
            "mean_ta": mean_ta,
            "mean_biz": mean_biz,
            "spread_all": spread_all,
            "spread_3": spread_3,
            "ta_diff_3": ta_diff_3,
            "all_ceiling": all_ceiling,
            "all_zero": all_zero,
            "timeouts": timeouts,
            "drop_reason": "；".join(reasons),
            "per_harness": {
                h: {
                    "ta": int(float(hmap[h]["任务准确率"])),
                    "biz": float(hmap[h]["业务分"]),
                    "pit": str(hmap[h]["participated_in_time"]).lower() == "true",
                }
                for h in h_names if h in hmap
            },
        })

    keep_list, drop_list = [], []
    for mod in ("M01", "M03", "M04", "M06", "M07", "M08"):
        items = sorted(scored[mod], key=lambda x: (-x["quality_score"], -x["pit_rate"], -x["spread_3"], x["task_id"]))
        quota = TARGET_KEEP_QUOTAS[mod]
        keep_list.extend(items[:quota])
        drop_list.extend(items[quota:])

    assert len(keep_list) == 150 and len(drop_list) == 30, f"Counts mismatch: {len(keep_list)}/{len(drop_list)}"

    # Aggregate Harness means for 180 vs 150
    def agg_harness(task_ids: set[str]) -> dict[str, dict[str, float]]:
        out = {}
        for h in ("Codex", "OpenCode", "Gemini CLI", "独立 HOP"):
            rows = [by_task[t][h] for t in task_ids if h in by_task.get(t, {})]
            if not rows:
                continue
            out[h] = {
                "n": len(rows),
                "TA": round(statistics.mean(float(r["任务准确率"]) for r in rows) * 100.0, 2),
                "TC": round(statistics.mean(float(r["轨迹完成度"]) for r in rows), 2),
                "OS": round(statistics.mean(float(r["顺序满足度"]) for r in rows), 2),
                "FC": round(statistics.mean(float(r["专注度"]) for r in rows), 2),
                "BIZ": round(statistics.mean(float(r["业务分"]) for r in rows), 2),
                "PIT": round(statistics.mean(1.0 if str(r["participated_in_time"]).lower() == "true" else 0.0 for r in rows) * 100.0, 1),
            }
        return out

    keep_ids = {x["task_id"] for x in keep_list}
    stats_180 = agg_harness(set(all_tasks))
    stats_150 = agg_harness(keep_ids)

    plan_obj = {
        "total_screened": len(all_tasks),
        "keep_count": len(keep_list),
        "drop_count": len(drop_list),
        "quotas": TARGET_KEEP_QUOTAS,
        "stats_180": stats_180,
        "stats_150": stats_150,
        "keep_tasks": [x["task_id"] for x in sorted(keep_list, key=lambda x: x["task_id"])],
        "drop_tasks": sorted(drop_list, key=lambda x: (x["module"], x["quality_score"], x["task_id"])),
    }
    plan_json.write_text(json.dumps(plan_obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    # Build concise Markdown report
    md = [
        "# HOP-Bench 180 → 150 真实模型（DeepSeek-Flash × 4 Harness）筛选报告",
        "",
        f"- 实测题库：`repo-185/harbor_tasks`（180 题 × 4 端 = {sum(len(v) for v in by_task.values())} 跑）",
        f"- 模型：`{m01_p3.MODEL_NAME}` ｜ 实验组：`Stress`",
        "",
        "## 一、四端平均指标对比（全量 180 题 vs 精选 150 题）",
        "",
        "### 全量 180 题",
        "| Harness | 样本数 | 任务准确率 TA(%) | 轨迹完成度 TC(%) | 顺序满足度 OS(%) | 专注度 FC(%) | 业务分均分 | 原生触发率 PIT(%) |",
        "|:---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for h, s in stats_180.items():
        md.append(f"| {h} | {s['n']} | {s['TA']:.2f} | {s['TC']:.2f} | {s['OS']:.2f} | {s['FC']:.2f} | **{s['BIZ']:.2f}** | {s['PIT']:.1f}% |")
    md.extend([
        "",
        "### 精选 150 题（淘汰 30 题后）",
        "| Harness | 样本数 | 任务准确率 TA(%) | 轨迹完成度 TC(%) | 顺序满足度 OS(%) | 专注度 FC(%) | 业务分均分 | 原生触发率 PIT(%) |",
        "|:---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for h, s in stats_150.items():
        md.append(f"| {h} | {s['n']} | {s['TA']:.2f} | {s['TC']:.2f} | {s['OS']:.2f} | {s['FC']:.2f} | **{s['BIZ']:.2f}** | {s['PIT']:.1f}% |")

    # Module x Domain matrix for 150 kept
    grid = defaultdict(Counter)
    for x in keep_list:
        grid[x["module"]][x["domain"]] += 1
    md.extend([
        "",
        "## 二、精选 150 题模块 × 领域分布",
        "",
        "| 模块 | 金融 (`fin`) | 医疗 (`med`) | 安全 (`sec`) | 运维 (`ops`) | 保留合计 | 原 180 题 | 淘汰数 |",
        "|:---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    tot_d = Counter()
    for mod in ("M01", "M03", "M04", "M06", "M07", "M08"):
        c = grid[mod]
        for k in ("fin", "med", "sec", "ops"):
            tot_d[k] += c[k]
        orig_n = len(scored[mod])
        kept_n = sum(c.values())
        md.append(f"| **{mod}** | {c['fin']} | {c['med']} | {c['sec']} | {c['ops']} | **{kept_n}** | {orig_n} | -{orig_n - kept_n} |")
    md.append(f"| **合计** | **{tot_d['fin']}** | **{tot_d['med']}** | **{tot_d['sec']}** | **{tot_d['ops']}** | **150** | **180** | **-30** |")

    md.extend([
        "",
        "## 三、淘汰的 30 道题目清单及依据",
        "",
        "| # | 题号 | 模块 | 领域 | Codex | OpenCode | Gemini | HOP | PIT率 | 4端极差 | 淘汰依据 |",
        "|---:|:---|:---|:---|---:|---:|---:|---:|---:|---:|:---|",
    ])
    for idx, x in enumerate(sorted(drop_list, key=lambda d: (d["module"], d["quality_score"], d["task_id"])), 1):
        ph = x["per_harness"]
        def _fmt(h: str) -> str:
            if h not in ph: return "-"
            return f"{ph[h]['ta']}/{ph[h]['biz']:.1f}"
        md.append(
            f"| {idx} | `{x['task_id']}` | {x['module']} | {x['domain']} | "
            f"{_fmt('Codex')} | {_fmt('OpenCode')} | {_fmt('Gemini CLI')} | {_fmt('独立 HOP')} | "
            f"{x['pit_rate']*100:.0f}% | {x['spread_all']:.1f} | {x['drop_reason']} |"
        )

    report_md.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\nANALYSIS COMPLETE -> {report_md} & {plan_json}", flush=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks-dir", type=Path, default=ROOT / "repo-185/harbor_tasks")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--timeout", type=int, default=480)
    ap.add_argument("--jobs-root", type=Path, default=ROOT / "audit_runs/screening_180")
    ap.add_argument("--csv", type=Path, default=ROOT / "audit_reports/screening_180_matrix.csv")
    ap.add_argument("--report", type=Path, default=ROOT / "audit_reports/screening_180_to_150.md")
    ap.add_argument("--plan", type=Path, default=ROOT / "audit_reports/keep_150_drop_30.json")
    ap.add_argument("--resume", action="store_true", default=True)
    ap.add_argument("--analyze-only", action="store_true")
    args = ap.parse_args()

    args.jobs_root.mkdir(parents=True, exist_ok=True)
    args.csv.parent.mkdir(parents=True, exist_ok=True)

    if args.analyze_only:
        analyze_and_curate(args.csv, args.tasks_dir, args.report, args.plan)
        return

    ensure_api_key_in_env()
    tasks = sorted(p.name for p in args.tasks_dir.iterdir() if p.is_dir() and (p / "task.toml").exists())

    done = set()
    if args.resume and args.csv.is_file():
        with args.csv.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                done.add((r["task_id"], r["Harness"]))

    work = []
    for tid in tasks:
        for cli in HARNESSES:
            if (tid, m01_p3.HARNESS_DISPLAY[cli]) not in done:
                work.append((tid, cli))

    print(f"=== 180-Task x 4-Harness Screening: {len(work)} pending ({len(done)} done), workers={args.workers} ===", flush=True)
    t_all = time.monotonic()
    completed = len(done)
    total = len(tasks) * len(HARNESSES)

    for i in range(0, len(work), 24):
        subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        chunk = work[i:i + 24]
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [pool.submit(run_one, tid, cli, args.jobs_root, args.csv, args.tasks_dir, args.timeout) for tid, cli in chunk]
            for f in concurrent.futures.as_completed(futs):
                try:
                    f.result()
                except Exception as exc:
                    print(f"TRIAL EXC: {type(exc).__name__}: {exc}", flush=True)
                completed += 1
        elapsed_m = (time.monotonic() - t_all) / 60.0
        print(f"--- Progress: {completed}/{total} ({completed/total*100:.1f}%) | elapsed={elapsed_m:.1f}m ---", flush=True)

    subprocess.run(["docker", "network", "prune", "-f"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    analyze_and_curate(args.csv, args.tasks_dir, args.report, args.plan)


if __name__ == "__main__":
    main()
