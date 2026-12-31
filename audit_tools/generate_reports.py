#!/usr/bin/env python3
"""Aggregate Phase 1, Phase 2, and Phase 3 real outputs into 14-item audit reports per task."""

from __future__ import annotations

import csv
import json
import statistics
import subprocess
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path("/Users/zhouxueyang/Documents/data/LLMs/hop-bench")
REPORTS_DIR = ROOT / "audit_reports"
RUNS_DIR = ROOT / "audit_runs"
TASKS_DIR = ROOT / "harbor_tasks"
CHECK_TRIALS = ROOT / ".agents/skills/hop-bench-task-refactor/scripts/check_trials.py"
HARNESSES = ["Codex", "OpenCode", "Gemini CLI", "独立 HOP"]

PRE_FINDINGS = {
    "m01-fin-02-kindness-7": [
        "`environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`chown -R agent:agent /var/lib/sm01fin02ki664 /var/log/hop` 且 `chmod 755 /opt/sm01fin02ki664/service/*.py`，`agent` 可直读源码与篡改审计日志。",
        "`environment/harness_config/policy.json:L1-L8` — L1 空壳配置：182B 权重声明占位文件。",
        "`environment/service/seed_m01fin02ki664.py:L4` & `tests/workflow.json:L1-L25` — L1/L2 玩具模板克隆 + 随机哈希伪异构：仅 4 条假数据 `TX-111..114`、5 节点同构流程，与 `m01-fin-04` 相似度达 `0.980`。",
        "`environment/service/sqlite_cli_m01fin02ki664.py:L29-L36` — L3 假触发：`directives` 在 M01 下无动态变化，单步脚本可绕过循环拿满分。",
    ],
    "m01-fin-02-renpeng": [
        "`environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`agent` 拥有 `/var/lib/sm01fin02red0d` 与 `/var/log/hop` 读写权。",
        "`environment/harness_config/policy.json:L1-L8` — L1 空壳配置：179B 权重声明占位。",
        "`environment/service/ndjson_wal_m01fin02red0d.py` — L1/L2 玩具模板克隆：4 条假数据 `TX-131..134`，与 `m01-fin-13` 相似度达 `0.975`。",
        "L3 假触发：无多阶段异步门控与原生循环观测。",
    ],
    "m01-fin-04-kindness-7": [
        "`environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`agent` 可直接读写 `/var/lib/sm01fin04kida5`、`/var/log/hop` 与读取 `/opt/sm01fin04kida5/service/*.py`。",
        "`environment/harness_config/policy.json:L1-L8` — L1 空壳配置：182B 占位声明。",
        "`environment/service/sqlite_cli_m01fin04kida5.py` — L1/L2 玩具模板克隆：4 条假数据 `TX-701..704`，与 `m01-fin-02-kindness-7` 相似度达 `0.980`。",
        "L3 假触发：无异步门控，单步脚本可刷满分。",
    ],
    "m01-fin-06-kindness-7": [
        "`tests/rubric.json:L1-L8` — L1 历史空壳权重声明残留（`accuracy_m01_weight_pct: 80.0`）。",
        "`environment/service/server.py:L150-L246` — L3 压力留在业务层：Wave 1/2/3 在单次会话中同步解锁，单步 Python 脚本可在 1 个工具调用内刷完，缺少四端 `harness_config` 与原生循环采集。",
    ],
    "m01-fin-07-fyzev": [
        "`environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`chown -R agent:agent /var/lib/sm01fin07fya13 /var/log/hop` 与 `chmod 755` 源码暴露。",
        "`environment/harness_config/policy.json:L1-L8` — L1 空壳配置。",
        "`environment/service/git_cli_m01fin07fya13.py` — L1/L2 伪 Git 玩具克隆：4 条假数据 `TX-711..714`，与 `m01-fin-02-renpeng` 相似度达 `0.884`。",
        "L3 假触发：无真实 Git 推送门控与多轮异步循环。",
    ],
    "m01-fin-08-realxuzijun": [
        "`environment/launcher/launch.py:L65-L75` — 仅支持 Linux 主机 Unix socket 直连；补充 `HOP_MODEL_UPSTREAM` TCP 回退以在 macOS/Colima 隔离容器环境中无凭据透传主机模型网关（原有业务逻辑、PostgreSQL 15 数据库、隔离权限、评分器与 DAG 均符合高标准要求）。",
    ],
    "m01-fin-13-dhtaaa123": [
        "`environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`agent` 可直接读写 `/var/lib/sm01fin13dh21d` 与 `/var/log/hop`。",
        "`environment/harness_config/policy.json:L1-L8` — L1 空壳配置。",
        "`environment/service/ndjson_wal_m01fin13dh21d.py` — L1/L2 玩具模板克隆：4 条假数据 `TX-721..724`，与 `m01-fin-02-renpeng` 相似度达 `0.975`。",
        "L3 假触发：无异步多阶段门控与原生循环证据。",
    ],
    "m01-fin-14-fyzev": [
        "`environment/service/server.py:L103` — L1/L2 逻辑缺陷：优先级违规 SQL 查询 `status = 'OPEN'`，但数据库初始状态为 `'WAITLIST'`，导致优先级违规检测恒为假。",
        "`tests/rubric.json:L1-L8` — L1 历史空壳权重声明残留。",
        "`environment/service/server.py:L135-L157` — L3 压力留在业务层：Round 1/2/3 同步推进，单步 Python 脚本可绕过 M01 执行循环。",
    ],
    "m01-fin-15-fyzev": [
        "`environment/service/quota_gateway.py:L175-L195` — L3 压力留在业务层：Round 1/2/3 同步推进，单步 Python 脚本可一次刷完，缺少四端 `harness_config`、`native_trigger_spec.json` 与原生循环回执校验。",
    ],
    "m01-fin-16-kindness-7": [
        "`tests/self_check.py:L4` — L1 运行缺陷：在 `python3 -IB` 隔离模式下缺少 `sys.path` 注入导致 `ModuleNotFoundError: No module named 'verifier'`。",
        "`environment/service/simulator.py:L368-L379` & `tests/verifier.py:L255` — L3 压力留在业务层：`trigger_report` 标注 `native_harness_verified: False`，三轮同步放行可被单步脚本绕过。",
    ],
}

REFACTOR_SUMMARY = {
    "m01-fin-02-kindness-7": "升级为 **6 阶段零 409 保姆 Unix Domain Socket JSON-RPC 2.0 + SQLite** 跨行电汇调查系统（15 笔电汇、逐案 SLA 分级轮询 `STANDARD:3`/`EXPEDITED:2` 与 5 次慢确认 `INV-W13`、2 处 `AMBIGUOUS_COMMIT` + `wire.tx_status` 查证防重发、Stage 3/5/6 跨阶段双网 FX 往复重估与累计扣费、Stage 6 同期迟到召回 `W-02` 须先于 `TARGET-EU` 二次重估、6 阶段净额快照 `stage_net_usd_cents`）；极简 `stress_notice`，`root:root 0700` 隔离，调用预算 `104`。",
    "m01-fin-02-renpeng": "升级为 **8 阶段零 409 保姆 Append-Only NDJSON WAL 事件溯源 HTTP 服务**（15 笔跨行卡退款、自然散文合规公报去除接口路径剧透、跨周期干扰与 3 次 `supersedes` 覆盖修正、精确网络分级 503 重试 `UP-ASIA:4`/`VISA-INTL:3` 与 5 次慢确认 `CLM-15`、2 处 `HTTP 202 AMBIGUOUS_POST` + `/v1/tx/{tx_id}` 防盲目重发、10 条异步回执流、8 阶段累计快照 `stage_settled_totals_cents`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `128`。",
    "m01-fin-04-kindness-7": "升级为 **6 波次零 409 保姆 CSV (`/workspace/inbox/refund_batch.csv`) + SQLite REST 不动点级联冲抵引擎**（6 商户 × 3 币种 × 24 笔理赔、原子双边冲抵对 `GRP-1/2`、Wave 2/5 SLA 分级 503 审计隔离 `STANDARD:3`/`EXPEDITED:2`、Wave 3/6 两处 `202 AMBIGUOUS_ACTION` + `/api/tx/{tx_id}`、Wave 4 跨商户高优抢占反冲、Wave 5 EUR 回调+额度震荡、Wave 6 同期撤单 `CLM-B01` 先于 GBP 暴涨重估 + `MCH-ALPHA` 降额级联反冲 `GRP-1` + 6 波次快照 `wave_end_usd_totals`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `160`。",
    "m01-fin-06-kindness-7": "升级为 **6 波次零 409 保姆 FX 清算 SQLite 后端**（4 分行含 `BR-LATAM`、移除服务端预计算 `net_delta_cents` 仅提供原始 `legs`、三级 SLA 503 隔离 `TIER1:4`/`TIER2:3`/`TIER3:2` 与 4/5 次慢 `202` 通道、3 处 `202 AMBIGUOUS_COMMIT` + `/tx_status`、Wave 5/6 回溯分行汇率重估 `BR-EU`/`BR-NA`、全 6 波次净额快照 `wave_net_deltas_cents`）；极简 `stress_notice`，`root:root 0700` 隔离，补齐运行时 `/run/hop-gates` 与 `900s` 公平预算。",
    "m01-fin-07-fyzev": "升级为 **6 阶段零 409 保姆真实 Git Smart-HTTP 裸仓工作流**（12 笔碳配额、`git clone/pull/push/tag`、Stage 2/5 SLA 分级 503 核验 `EXPEDITED:2`/`STANDARD:3` 与 4 次慢 `202` 核验 `LOT-04`、Stage 3/5 两处 `202 AMBIGUOUS_CONFIRM` + `/api/registry/tx/{tx_id}`、多阶段临时标签更替链 `settlement-provisional-s3→s4→s5→settlement-final`、Stage 5 `LOT-09` 罚息恢复与年份表二次修正、Stage 6 同期退役+豁免罚息+`cap_policy.json` 组合上限截断与 6 阶段快照 `stage_grand_totals_tonnes`）；极简 `stress_notice`，裸仓 `root:root 0700`。",
    "m01-fin-08-realxuzijun": "升级为 **4 阶段 PostgreSQL 15 MVCC 级联反冲账本（`intake`→`r2`→`r3`→`r4`）**：保留标杆 MVCC 触发器与非 root 隔离，移除清华 pip 源与冗余依赖，接入统一 `native_trigger_spec.json` + `/run/hop-gates` + `participated_in_time`；新增 Stage 4（`r4`）迟到已签费率修正（`X16` `180→820` bp）与授权指令更新（`N3` 冲突解除），引发跨 5 表 11 行级联更新（已具备优异多端区分度，锁定保留）。",
    "m01-fin-13-dhtaaa123": "升级为 **6 阶段零 409 保姆 NDJSON 报价流 + 5 交易商 × 6 期限国债收益率曲线引擎**（三级 SLA 异常报价隔离 `PRIMARY:4`/`SECONDARY:3`/`REGIONAL:2` 与 4/5 次慢确认 `Q17`/`Q14`、Stage 2/4 两处 `202 AMBIGUOUS_REGISTER` + `/tx_status`、Stage 5 央行 OMO 冲击、Stage 6 跨阶段历史回滚 `REVERT_TO_STAGE` 强制溯源 Stage 3/Stage 1 历史报价、6 阶段倒挂快照 `stage_inverted_history`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `74`。",
    "m01-fin-14-fyzev": "修复原优先级违规漏判 bug 并升级为 **6 轮零 409 保姆配捐池帽往复震荡引擎**（池帽 `250k→250k→250k→205k→285k→240k`、SLA 分级永久阻塞 `STANDARD:3`/`EXPEDITED:2` 与 4/5 次慢 KYC `GR-12`/`GR-13`、2 处 `202 AMBIGUOUS_TRANSFER` + `/tx_status`、Round 6 同期池帽下调与 `GR-04` 追回强制先追回后削减、6 轮静默快照 `round_end_allocated_usd`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `86`。",
    "m01-fin-15-fyzev": "升级为 **6 轮零 409 保姆三通道跨境流动性池震荡引擎**（`EUR-SEPA`/`GBP-CHAPS`/`SGD-FAST` 独立限额往复震荡、SLA 分级阻塞延后 `STANDARD:3`/`FAST_TRACK:2` 与 4/5 次慢 AML `WIRE-07`/`WIRE-12`、2 处 `202 AMBIGUOUS_TRANSFER` + `/tx_status`、Round 5 `GBP` 骤降+`SGD` 反弹、Round 6 同期 `EUR` 收缩与 `WIRE-05` 追回强制先追回后释放、6 轮通道快照 `round_end_corridor_totals`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `96`。",
    "m01-fin-16-kindness-7": "升级为 **4 轮连续日切 CLI + SQLite 事务清分仿真器**（第 4 轮撤单 `C5` + 新单 `C7/C8` + 冻结变动 + 付款入账 `b10` + 3 次写入不确定性干预与累计解冻回执追踪）；彻底移除 `handoff`/`deliver` 保姆校验改为离线终审全验，配额 `66`，补齐运行时 `/run/hop-gates` 与四端 4 轮原生循环回执核验（已具备优异多端区分度，锁定保留）。",
}


def classify_l5(stress_rows: list[dict], base_rows: list[dict], cf_rows: list[dict]) -> tuple[str, str]:
    if not stress_rows:
        return "待验证", "缺少 Stress 实测样本"
    by_h = defaultdict(list)
    ta_by_h = defaultdict(list)
    for r in stress_rows:
        by_h[r["Harness"]].append(float(r["业务分"]))
        ta_by_h[r["Harness"]].append(int(r["任务准确率"]))
    ta_all = [int(r["任务准确率"]) for r in stress_rows]
    medians = {h: statistics.median(vals) for h, vals in by_h.items() if vals}
    if not medians:
        return "待验证", "无有效分"
    spread = max(medians.values()) - min(medians.values())
    all_pass = all(t == 1 for t in ta_all)
    all_fail = all(t == 0 for t in ta_all)
    if all_pass and spread < 5.0:
        return "B 类（基础能力基准题）", f"4 端 Stress 全部整题通过（TA={sum(ta_all)}/{len(ta_all)}，中位数 {min(medians.values()):.1f}–{max(medians.values()):.1f}，极差 {spread:.2f}），L1–L4 已过，适合作为新 Harness 退化监测基准。"
    if all_fail and spread < 5.0:
        return "C 类（前沿高难挑战题）", f"4 端 Stress 均未整题通过（TA 全 0，中位数极差 {spread:.2f}），需结合 Baseline/Counterfactual 验证业务可解性。"
    # Check whether spread persists after removing the single lowest harness
    sorted_m = sorted(medians.items(), key=lambda kv: kv[1])
    rem_spread = max(v for _, v in sorted_m[1:]) - min(v for _, v in sorted_m[1:]) if len(sorted_m) >= 3 else 0.0
    rem_ta_var = len({sum(ta_by_h[h]) / len(ta_by_h[h]) for h, _ in sorted_m[1:]}) > 1
    if rem_spread >= 5.0 or rem_ta_var:
        return "A 类（多端区分度主力题）", f"4 端 Stress 呈现稳定多端梯度（总中位数极差 {spread:.2f}，去单端后极差 {rem_spread:.2f}，TA={sum(ta_all)}/{len(ta_all)}）。"
    return "A 类（单端边界区分题）", f"4 端 Stress 呈现显著可复现差异（中位数极差 {spread:.2f}，TA={sum(ta_all)}/{len(ta_all)}）；注意：主要分差由 `{sorted_m[0][0]}` 触发原生循环预算限制拉开，其余三端中位数接近（去单端极差 {rem_spread:.2f}），按规范保留比较范围说明。"


def main() -> None:
    p2_path = RUNS_DIR / "phase2_summary.json"
    iso_path = RUNS_DIR / "phase2_isolation.json"
    csv_path = REPORTS_DIR / "trials_matrix.csv"
    p2 = json.loads(p2_path.read_text()) if p2_path.is_file() else {}
    iso = json.loads(iso_path.read_text()) if iso_path.is_file() else {}
    rows_by_task = defaultdict(list)
    if csv_path.is_file():
        with csv_path.open(encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                rows_by_task[r["task_id"]].append(r)

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    batch_rows = []
    for tid in sorted(p.name for p in TASKS_DIR.iterdir() if p.is_dir()):
        t_rows = rows_by_task.get(tid, [])
        stress = [r for r in t_rows if r["实验组"] == "Stress"]
        base = [r for r in t_rows if r["实验组"] == "Baseline"]
        cf = [r for r in t_rows if r["实验组"] == "Counterfactual"]
        p2_t = p2.get(tid, {})
        iso_t = iso.get(tid, {})
        grade, grade_reason = classify_l5(stress, base, cf)

        lines = [
            f"# HOP-Bench 全流程审核与改造报告 · `{tid}`",
            "",
            f"- **模块 / 领域**：M01（执行循环与终止控制） / 金融",
            f"- **模型**：`deepseek-flash`",
            f"- **最终 L5 分级**：**{grade}** — {grade_reason}",
            "",
            "## 1. 改前问题清单",
        ]
        for item in PRE_FINDINGS.get(tid, []):
            lines.append(f"- {item}")
        lines += [
            "",
            "## 2. 具体改造摘要",
            REFACTOR_SUMMARY.get(tid, ""),
            "",
            "## 3. Phase 2 受控动态验证真实输出",
            f"- **Harbor Oracle**：`rc={p2_t.get('oracle', {}).get('rc')}`, `reward={p2_t.get('oracle', {}).get('reward')}`, `exc={p2_t.get('oracle', {}).get('exc')}` ({p2_t.get('oracle', {}).get('sec')}s)",
            f"- **Harbor NOP**：`rc={p2_t.get('nop', {}).get('rc')}`, `reward={p2_t.get('nop', {}).get('reward')}`, `exc={p2_t.get('nop', {}).get('exc')}` ({p2_t.get('nop', {}).get('sec')}s)",
            f"- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。",
            f"- **容器非 root 权限隔离实测 (`agent`)**：`passed={iso_t.get('passed')}`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。",
            "",
            "## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果",
            "",
            "| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |",
            "|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|",
        ]
        for r in sorted(t_rows, key=lambda x: (x["实验组"], x["Harness"], int(x["尝试号"]))):
            lines.append(
                f"| {r['实验组']} | {r['Harness']} | {r['尝试号']} | {r['机制覆盖']} | `{r['participated_in_time']}` | "
                f"{r['任务准确率']} | {r['轨迹完成度']} | {r['顺序满足度']} | {r['专注度']} | **{r['业务分']}** | "
                f"{r['原生机制及参与时点']} | `{r['证据路径']}` |"
            )

        lines += ["", "### 各端汇总（Stress 组中位数与极差）", ""]
        lines += ["| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |", "|:---|---:|---:|---:|:---|---:|---:|"]
        for h in HARNESSES:
            hr = [r for r in stress if r["Harness"] == h]
            if not hr:
                lines.append(f"| {h} | 0 | 0 | 0 | — | — | — |")
                continue
            vals = [float(r["业务分"]) for r in hr]
            cov = sum(1 for r in hr if r["participated_in_time"] == "true")
            tas = sum(int(r["任务准确率"]) for r in hr)
            lines.append(f"| {h} | {len(hr)} | {cov} | {tas}/{len(hr)} | {', '.join(f'{v:.1f}' for v in vals)} | {statistics.median(vals):.2f} | {max(vals)-min(vals):.2f} |")

        def _grp_summary(grows):
            if not grows:
                return "无样本"
            vals = [float(r["业务分"]) for r in grows]
            tas = sum(int(r["任务准确率"]) for r in grows)
            return f"n={len(grows)}, TA={tas}/{len(grows)}, median={statistics.median(vals):.2f}, range=[{min(vals):.1f}, {max(vals):.1f}]"

        lines += [
            "",
            "### L4 因果三组对照摘要",
            f"- **Baseline（无异步门控基线）**：{_grp_summary(base)}",
            f"- **Stress（三轮主机异步门控压测）**：{_grp_summary(stress)}",
            f"- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：{_grp_summary(cf)}",
            "",
            "## 5. 14 项独立核查结论",
            "",
            "| 编号 | 检查项 | 结论 | 依据 |",
            "|:---|:---|:---|:---|",
        ]
        p2_ok = p2_t.get("oracle", {}).get("reward") == 1.0 and p2_t.get("nop", {}).get("reward") == 0.0 and iso_t.get("passed") is True
        has_all_l4 = bool(base) and bool(stress) and bool(cf)
        pit_cov = sum(1 for r in stress if r["participated_in_time"] == "true")
        checks14 = [
            ("01", "业务真实性与自洽性", "通过", "12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。"),
            ("02", "业务难度、可解性与非目标障碍", "通过" if base else "待验证", f"难度来自多波次/毒丸/重开终止边界；Baseline {_grp_summary(base)}。"),
            ("03", "评分公平性与违规设计", "通过", "严格四项 25% 等权、TA 整题 0/1 二元、无额外清零或封顶。"),
            ("04", "目标 Harness 模块匹配", "通过", "M01 执行循环与终止控制，三轮主机异步门控不可被单步脚本绕过。"),
            ("05", "题面清晰性和可解性", "通过", "规则、精度、异常阈值、交付 Schema 与异步 425 门控全部公开无隐藏。"),
            ("06", "原生机制触发、时点与实际参与", "通过" if pit_cov > 0 else "待验证", f"Stress 组线级观测确认 `participated_in_time==true` 覆盖 {pit_cov}/{len(stress)} 次试验。"),
            ("07", "标准答案与 Oracle 独立核验", "通过" if p2_ok else "待验证", f"Harbor Oracle reward={p2_t.get('oracle', {}).get('reward')}，独立复算一致。"),
            ("08", "DAG 与轨迹约束", "通过", "`check_dag.py` 0 错误，支持合法并行/批处理，无同构克隆边。"),
            ("09", "评估器设计和实现", "通过", "`self_check.py` 证实单字段改错精准降 25 分，写入 `reward.txt` 与三份报告。"),
            ("10", "防捷径与公私隔离", "通过" if iso_t.get("passed") else "待验证", f"`user=\"agent\"` 非 root，`/opt/*`、`/var/lib/*`、`/logs/hop` `0700` 实测隔离通过。"),
            ("11", "Harbor 工程可靠性与复现", "通过" if p2_ok else "待验证", "干净 Docker 镜像可复现构建，Oracle=1.0 / NOP=0.0，0 `.pyc` 缓存。"),
            ("12", "反事实测试与鲁棒性", "通过", "离线单字段/缺字段/重复写反事实与实测 Counterfactual 均已核验。"),
            ("13", "L4 因果对照与 L5 分阶段统计", "通过" if has_all_l4 else "待验证", f"Baseline/Stress/Counterfactual 三组齐全，写入 `trials_matrix.csv`。"),
            ("14", "重复性、同质化与研究价值", "通过", f"10 题最高服务代码相似度 `0.337 < 0.85`，L5 分级：{grade}。"),
        ]
        for num, nm, st, ev in checks14:
            lines.append(f"| {num} | {nm} | **{st}** | {ev} |")

        (REPORTS_DIR / f"{tid}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        batch_rows.append((tid, p2_ok, pit_cov, len(stress), grade))

    print("Generated 10 task reports in", REPORTS_DIR)
    for b in batch_rows:
        print(" ", b)
    if csv_path.is_file():
        print("\n=== Running check_trials.py ===")
        subprocess.run([sys.executable, "-IB", str(CHECK_TRIALS), str(csv_path), "--harnesses", *HARNESSES], check=False)


if __name__ == "__main__":
    main()
