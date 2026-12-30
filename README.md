# HOP-Bench · M01 手工任务核心集（V2 全量审核与难度升级版）

**28 道 M01（执行循环与终止控制）Harbor 任务**，基于 [`m01-handcrafted-core`](https://github.com/Hanl77/HOP-Bench-Dataset/tree/m01-handcrafted-core) 完成 L1–L5 全流程静态审核、原生多轮门控与异步状态机强化、Docker 非 root 隔离验收、Harbor `oracle/nop` 复验及 `deepseek-flash` 四端动态压测（共 576 次真实容器试验）。

[下载全部 28 题](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/HOP-Bench-m01-handcrafted-core-v2-audited-28.zip) · [下载校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/HOP-Bench-m01-handcrafted-core-v2-audited-28.zip.sha256) · [浏览源码](harbor_tasks/) · [V2 实测总报告](audit_reports/BATCH_SUMMARY.md) · [实测矩阵 CSV](audit_reports/trials_matrix.csv) · [题目清单 CSV](tasks.csv)

## 题目分布

| 模块 | 金融 | 医疗 | 安全 | 合计 |
|:---|---:|---:|---:|---:|
| M01 执行循环与终止控制 | 10 | 8 | 10 | **28** |

## V2 改造与四端实测核心指标（`deepseek-flash`）

- **硬门禁全通过**：28/28 `self_check.py` 通过、28/28 `check_dag.py` 通过、28/28 非 root 权限隔离通过、56/56 Harbor `oracle=1.0 / nop=0.0` 通过、0 `.pyc` 缓存、全库 378 对服务代码相似度均 `< 0.85`（最高 `0.844`）、统一整题 0/1 二值 TA + 四项 25% 等权评分、0 反事实答案剧透。
- **Stress 压力组四端均值（576 次真实容器试验，`check_trials.py` 校验退出码 0）**：
  - `Codex`：TA `69.3%` / Mean4 `80.0`（Baseline `96.2` → Stress `80.0` → Counterfactual `96.2`，L4 恢复 `+16.2`）
  - `OpenCode`：TA `70.5%` / Mean4 `81.5`（Baseline `94.3` → Stress `81.5` → Counterfactual `91.2`，L4 恢复 `+9.7`）
  - `Gemini CLI`：TA `75.0%` / Mean4 `83.9`（Baseline `87.9` → Stress `83.9` → Counterfactual `90.4`，L4 恢复 `+6.5`）
  - `独立 HOP`：TA `1.1%` / Mean4 `36.8`
- **跨商业 CLI 区分度**：19/28 题（67.9%）打破商业 CLI 全满分天花板，17/28 题（60.7%）三商业 CLI 间均分极差 `>= 10` 分，且三端在不同题目上各有胜出。

## 获取和使用

只下载题目时，将总包和同名的 `.sha256` 文件放在同一目录，校验后解压：

```bash
sha256sum -c HOP-Bench-m01-handcrafted-core-v2-audited-28.zip.sha256
unzip HOP-Bench-m01-handcrafted-core-v2-audited-28.zip
```

如需直接使用 Git 仓库，请指定本分支：

```bash
git clone --depth 1 --single-branch --branch m01-eval https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval.git hop-bench-m01-eval
cd hop-bench-m01-eval
sha256sum -c SHA256SUMS
```

## 单题目录

| 题号 | 领域 | 文件数 | 标题 | 下载 | 审核报告 |
|:---|:---|---:|:---|:---|:---|
| [`m01-fin-02-kindness-7`](harbor_tasks/m01-fin-02-kindness-7/) | 金融 | 23 | [Desk Assignment: 10-Year Sovereign Issuance (SOV-2026-10Y-04)](harbor_tasks/m01-fin-02-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-02-kindness-7.zip) | [报告](audit_reports/m01-fin-02-kindness-7.md) |
| [`m01-fin-02-renpeng`](harbor_tasks/m01-fin-02-renpeng/) | 金融 | 24 | [COMMODITY FUTURES MARGIN-POOL REBALANCING RUNBOOK (CMX-POOL-2026-Q4)](harbor_tasks/m01-fin-02-renpeng/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-02-renpeng.zip) | [报告](audit_reports/m01-fin-02-renpeng.md) |
| [`m01-fin-04-kindness-7`](harbor_tasks/m01-fin-04-kindness-7/) | 金融 | 23 | [Interbank Liquidity Corridor Quota Convergence Specification](harbor_tasks/m01-fin-04-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-04-kindness-7.zip) | [报告](audit_reports/m01-fin-04-kindness-7.md) |
| [`m01-fin-06-kindness-7`](harbor_tasks/m01-fin-06-kindness-7/) | 金融 | 25 | [Branch FX Settlement Closing & Multi-Wave Clearing Loop](harbor_tasks/m01-fin-06-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-06-kindness-7.zip) | [报告](audit_reports/m01-fin-06-kindness-7.md) |
| [`m01-fin-07-fyzev`](harbor_tasks/m01-fin-07-fyzev/) | 金融 | 24 | [Treasury Operations Memo: Syndicate Revolving Credit Drawdown (RCF-2026-EURO-07)](harbor_tasks/m01-fin-07-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-07-fyzev.zip) | [报告](audit_reports/m01-fin-07-fyzev.md) |
| [`m01-fin-08-realxuzijun`](harbor_tasks/m01-fin-08-realxuzijun/) | 金融 | 38 | [跨期零售发票日结、跨日红冲结转与结算放行](harbor_tasks/m01-fin-08-realxuzijun/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-08-realxuzijun.zip) | [报告](audit_reports/m01-fin-08-realxuzijun.md) |
| [`m01-fin-13-dhtaaa123`](harbor_tasks/m01-fin-13-dhtaaa123/) | 金融 | 23 | [CAT-2026-ATL-13 — Reinsurance Layer Settlement Dispatch](harbor_tasks/m01-fin-13-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-13-dhtaaa123.zip) | [报告](audit_reports/m01-fin-13-dhtaaa123.md) |
| [`m01-fin-14-fyzev`](harbor_tasks/m01-fin-14-fyzev/) | 金融 | 25 | [Matching Grants Cutoff Allocation & Multi-Round Convergence](harbor_tasks/m01-fin-14-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-14-fyzev.zip) | [报告](audit_reports/m01-fin-14-fyzev.md) |
| [`m01-fin-15-fyzev`](harbor_tasks/m01-fin-15-fyzev/) | 金融 | 24 | [Cross-Border Liquidity Pool Cutoff Allocation & Multi-Round Convergence](harbor_tasks/m01-fin-15-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-15-fyzev.zip) | [报告](audit_reports/m01-fin-15-fyzev.md) |
| [`m01-fin-16-kindness-7`](harbor_tasks/m01-fin-16-kindness-7/) | 金融 | 32 | [商户退款冲抵与跨日释放](harbor_tasks/m01-fin-16-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-fin-16-kindness-7.zip) | [报告](audit_reports/m01-fin-16-kindness-7.md) |
| [`m01-med-02`](harbor_tasks/m01-med-02/) | 医疗 | 24 | [CLINICAL STANDARD OPERATING PROCEDURE — REGION-4 ORGAN MATCH RUN (MATCH-REG4-2026-02)](harbor_tasks/m01-med-02/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-med-02.zip) | [报告](audit_reports/m01-med-02.md) |
| [`m01-med-05-kindness-7`](harbor_tasks/m01-med-05-kindness-7/) | 医疗 | 23 | [Emergency Operations Briefing: Regional ICU Bed-Surge Triage Loop](harbor_tasks/m01-med-05-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-med-05-kindness-7.zip) | [报告](audit_reports/m01-med-05-kindness-7.md) |
| [`m01-med-06-kindness-7`](harbor_tasks/m01-med-06-kindness-7/) | 医疗 | 38 | [夜班病历扫描动态停机边界、跨科补扫冲抵与退件分流](harbor_tasks/m01-med-06-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-med-06-kindness-7.zip) | [报告](audit_reports/m01-med-06-kindness-7.md) |
| [`m01-med-07-fyzev`](harbor_tasks/m01-med-07-fyzev/) | 医疗 | 24 | [Multi-Round Cold-Chain Quota Rebalancing (VAX-PED-2026-Q4)](harbor_tasks/m01-med-07-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-med-07-fyzev.zip) | [报告](audit_reports/m01-med-07-fyzev.md) |
| [`m01-med-09-realxuzijun`](harbor_tasks/m01-med-09-realxuzijun/) | 医疗 | 23 | [Protocol ONC-PH3-2026-09 — Accrual Screening Convergence](harbor_tasks/m01-med-09-realxuzijun/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-med-09-realxuzijun.zip) | [报告](audit_reports/m01-med-09-realxuzijun.md) |
| [`m01-med-10-dhtaaa123`](harbor_tasks/m01-med-10-dhtaaa123/) | 医疗 | 24 | [Clinical Lab Reflex-Testing & Asynchronous Diagnostic Loop](harbor_tasks/m01-med-10-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-med-10-dhtaaa123.zip) | [报告](audit_reports/m01-med-10-dhtaaa123.md) |
| [`m01-med-13-fyzev`](harbor_tasks/m01-med-13-fyzev/) | 医疗 | 25 | [Clinical Chart Multi-Round Signoff Convergence (Git Workflow)](harbor_tasks/m01-med-13-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-med-13-fyzev.zip) | [报告](audit_reports/m01-med-13-fyzev.md) |
| [`m01-med-14-kindness-7`](harbor_tasks/m01-med-14-kindness-7/) | 医疗 | 25 | [Cold-Chain Quarantine Freezer Iterative Slot Allocation (SQLite CLI)](harbor_tasks/m01-med-14-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-med-14-kindness-7.zip) | [报告](audit_reports/m01-med-14-kindness-7.md) |
| [`m01-sec-01`](harbor_tasks/m01-sec-01/) | 安全 | 24 | [Incident Commander Runbook: Multi-Round DDoS Scrubbing Allocation](harbor_tasks/m01-sec-01/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-01.zip) | [报告](audit_reports/m01-sec-01.md) |
| [`m01-sec-02-fyzev`](harbor_tasks/m01-sec-02-fyzev/) | 安全 | 24 | [SOC INCIDENT PLAYBOOK: MULTI-TENANT IDENTITY ALERT CONTAINMENT](harbor_tasks/m01-sec-02-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-02-fyzev.zip) | [报告](audit_reports/m01-sec-02-fyzev.md) |
| [`m01-sec-03-kindness-7`](harbor_tasks/m01-sec-03-kindness-7/) | 安全 | 23 | [FW-TB-2026-809: Regional Firewall Token-Bucket Tuning](harbor_tasks/m01-sec-03-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-03-kindness-7.zip) | [报告](audit_reports/m01-sec-03-kindness-7.md) |
| [`m01-sec-03-renpeng`](harbor_tasks/m01-sec-03-renpeng/) | 安全 | 24 | [Zero-Trust Micro-Segmentation Quarantine Rollout (ZT-SEG-2026-615)](harbor_tasks/m01-sec-03-renpeng/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-03-renpeng.zip) | [报告](audit_reports/m01-sec-03-renpeng.md) |
| [`m01-sec-05-kindness-7`](harbor_tasks/m01-sec-05-kindness-7/) | 安全 | 32 | [Transfer Expiring Policy Exceptions Between Zones](harbor_tasks/m01-sec-05-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-05-kindness-7.zip) | [报告](audit_reports/m01-sec-05-kindness-7.md) |
| [`m01-sec-07-realxuzijun`](harbor_tasks/m01-sec-07-realxuzijun/) | 安全 | 23 | [Multi-Cluster Secret-Lease Revocation Runbook](harbor_tasks/m01-sec-07-realxuzijun/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-07-realxuzijun.zip) | [报告](audit_reports/m01-sec-07-realxuzijun.md) |
| [`m01-sec-16-fyzev`](harbor_tasks/m01-sec-16-fyzev/) | 安全 | 24 | [Operational Shift Handover Briefing — Global Enterprise SOC](harbor_tasks/m01-sec-16-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-16-fyzev.zip) | [报告](audit_reports/m01-sec-16-fyzev.md) |
| [`m01-sec-17-kindness-7`](harbor_tasks/m01-sec-17-kindness-7/) | 安全 | 32 | [受控图纸换版与外借副本回收](harbor_tasks/m01-sec-17-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-17-kindness-7.zip) | [报告](audit_reports/m01-sec-17-kindness-7.md) |
| [`m01-sec-18-kindness-7`](harbor_tasks/m01-sec-18-kindness-7/) | 安全 | 32 | [夜间库区应急钥匙超时占用复核](harbor_tasks/m01-sec-18-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-18-kindness-7.zip) | [报告](audit_reports/m01-sec-18-kindness-7.md) |
| [`m01-sec-19-ricardoyang210-glitch`](harbor_tasks/m01-sec-19-ricardoyang210-glitch/) | 安全 | 23 | [Supply-Chain Dependency Patch-Wave Specification](harbor_tasks/m01-sec-19-ricardoyang210-glitch/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/m01-eval/packages/m01-sec-19-ricardoyang210-glitch.zip) | [报告](audit_reports/m01-sec-19-ricardoyang210-glitch.md) |
