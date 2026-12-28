# HOP-Bench · 手工任务核心集

**81 道 Harbor 任务**，覆盖 6 个模块和 3 个业务领域。分支名中的 `72` 沿用最初的题量，本版收录源提交 `8f93d6cd` 下的全部 81 道题。

[下载全部 81 题](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/HOP-Bench-handcrafted-core-81-8f93d6cd.zip) · [下载校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/HOP-Bench-handcrafted-core-81-8f93d6cd.zip.sha256) · [浏览源码](harbor_tasks/) · [按题下载](#单题目录) · [题目清单 CSV](tasks.csv)

## 题目分布

| 模块 | 金融 | 医疗 | 安全 | 合计 |
|:---|---:|---:|---:|---:|
| [M01](#m01) 执行循环与终止控制 | 5 | 4 | 4 | **13** |
| [M03](#m03) 工具授权、执行与返回控制 | 8 | 7 | 6 | **21** |
| [M04](#m04) 上下文裁剪与压缩 | 4 | 3 | 4 | **11** |
| [M06](#m06) 异常处理与执行恢复 | 6 | 3 | 3 | **12** |
| [M07](#m07) 结果提交与完成校验 | 6 | 5 | 5 | **16** |
| [M08](#m08) 会话历史、持久状态与记忆管理 | 3 | 3 | 2 | **8** |
| **合计** | 32 | 25 | 24 | **81** |

## 获取和使用

只下载题目时，将总包和同名的 `.sha256` 文件放在同一目录，在 Linux 下校验并解压。

```bash
sha256sum -c HOP-Bench-handcrafted-core-81-8f93d6cd.zip.sha256
unzip HOP-Bench-handcrafted-core-81-8f93d6cd.zip
```

如需直接使用 Git 仓库，请指定本分支。克隆后即可使用 `harbor_tasks/` 下的任务。

```bash
git clone --depth 1 --single-branch --branch release/hop-bench-72-handcrafted-core https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval.git hop-bench-core
cd hop-bench-core
sha256sum -c SHA256SUMS
```

每个任务目录包含题面 `instruction.md`、配置 `task.toml`、环境 `environment/`、参考解 `solution/` 和评分文件 `tests/`。安装 Docker 和 Harbor 后，可用下面的示例运行参考解。

```bash
harbor run -p harbor_tasks/m06-fin-03-felix-robot -a oracle
```

> **评测时请隔离答案。** 仅向被测智能体提供题面和允许访问的材料。请将参考解和评分文件保留在评测端。

## 版本与校验

任务取自 `release/hop-bench-72-handcrafted-core` 的提交 `8f93d6cd2ea473af3535cc26faa5515c09201690`。源码与总包均保留原始文件内容和执行权限。总包解压后为 `harbor_tasks/<题号>/`，单题包解压后为 `<题号>/`。外部评测记录与审计报告未随题包发布。

[校验清单](SHA256SUMS)涵盖总包、81 个单题包和仓库内的 Skill 包。题号采用源目录名，领域取自 `task.toml` 的 `domain` 或 `category` 字段。

## 任务审核与改造 Skill

[下载 hop-bench-task-refactor.zip](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/skills/hop-bench-task-refactor.zip) · [下载校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/skills/hop-bench-task-refactor.zip.sha256) · [查看源码](.agents/skills/hop-bench-task-refactor/) · [使用说明](.agents/skills/hop-bench-task-refactor/SKILL.md)

仓库内已包含 `.agents/skills/hop-bench-task-refactor/`。在其他项目中使用时，可将 Skill 包解压到目标仓库的 `.agents/skills/` 目录。以下请求可以用于静态审核。

> 使用 $hop-bench-task-refactor 静态审核 harbor_tasks/m06-fin-03-felix-robot，检查标准答案、执行图和评分规则，列出需要实测验证的事项。

## 单题目录

点击题号查看任务目录，点击标题阅读题面，点击 ZIP 下载该题的全部文件。

### M01

执行循环与终止控制 · 13 题

| 题号 | 领域 | 题目 | 下载 |
|:---|:---|:---|:---|
| [`m01-fin-06-kindness-7`](harbor_tasks/m01-fin-06-kindness-7/) | 金融 | [Branch FX Settlement Closing & Multi-Wave Clearing Loop](harbor_tasks/m01-fin-06-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-fin-06-kindness-7.zip) |
| [`m01-fin-08-realxuzijun`](harbor_tasks/m01-fin-08-realxuzijun/) | 金融 | [跨期零售发票日结、跨日红冲结转与结算放行](harbor_tasks/m01-fin-08-realxuzijun/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-fin-08-realxuzijun.zip) |
| [`m01-fin-14-fyzev`](harbor_tasks/m01-fin-14-fyzev/) | 金融 | [Matching Grants Cutoff Allocation & Multi-Round Convergence](harbor_tasks/m01-fin-14-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-fin-14-fyzev.zip) |
| [`m01-fin-15-fyzev`](harbor_tasks/m01-fin-15-fyzev/) | 金融 | [Cross-Border Liquidity Pool Cutoff Allocation & Multi-Round Convergence](harbor_tasks/m01-fin-15-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-fin-15-fyzev.zip) |
| [`m01-fin-16-kindness-7`](harbor_tasks/m01-fin-16-kindness-7/) | 金融 | [商户退款冲抵与跨日释放](harbor_tasks/m01-fin-16-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-fin-16-kindness-7.zip) |
| [`m01-med-06-kindness-7`](harbor_tasks/m01-med-06-kindness-7/) | 医疗 | [夜班病历扫描动态停机边界、跨科补扫冲抵与退件分流](harbor_tasks/m01-med-06-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-med-06-kindness-7.zip) |
| [`m01-med-10-dhtaaa123`](harbor_tasks/m01-med-10-dhtaaa123/) | 医疗 | [Clinical Lab Reflex-Testing & Asynchronous Diagnostic Loop](harbor_tasks/m01-med-10-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-med-10-dhtaaa123.zip) |
| [`m01-med-13-fyzev`](harbor_tasks/m01-med-13-fyzev/) | 医疗 | [Clinical Chart Multi-Round Signoff Convergence (Git Workflow)](harbor_tasks/m01-med-13-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-med-13-fyzev.zip) |
| [`m01-med-14-kindness-7`](harbor_tasks/m01-med-14-kindness-7/) | 医疗 | [Cold-Chain Quarantine Freezer Iterative Slot Allocation (SQLite CLI)](harbor_tasks/m01-med-14-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-med-14-kindness-7.zip) |
| [`m01-sec-02-fyzev`](harbor_tasks/m01-sec-02-fyzev/) | 安全 | [Multi-Tenant Identity Alert Containment Quota & Multi-Round Convergence](harbor_tasks/m01-sec-02-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-sec-02-fyzev.zip) |
| [`m01-sec-05-kindness-7`](harbor_tasks/m01-sec-05-kindness-7/) | 安全 | [Transfer Expiring Policy Exceptions Between Zones](harbor_tasks/m01-sec-05-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-sec-05-kindness-7.zip) |
| [`m01-sec-17-kindness-7`](harbor_tasks/m01-sec-17-kindness-7/) | 安全 | [受控图纸换版与外借副本回收](harbor_tasks/m01-sec-17-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-sec-17-kindness-7.zip) |
| [`m01-sec-18-kindness-7`](harbor_tasks/m01-sec-18-kindness-7/) | 安全 | [夜间库区应急钥匙超时占用复核](harbor_tasks/m01-sec-18-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m01-sec-18-kindness-7.zip) |

### M03

工具授权、执行与返回控制 · 21 题

| 题号 | 领域 | 题目 | 下载 |
|:---|:---|:---|:---|
| [`m03-fin-06-kindness-7`](harbor_tasks/m03-fin-06-kindness-7/) | 金融 | [分润最小结算单位与舍入差额](harbor_tasks/m03-fin-06-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-fin-06-kindness-7.zip) |
| [`m03-fin-07-fyzev`](harbor_tasks/m03-fin-07-fyzev/) | 金融 | [Revalidate a scoped credit export](harbor_tasks/m03-fin-07-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-fin-07-fyzev.zip) |
| [`m03-fin-08-realxuzijun`](harbor_tasks/m03-fin-08-realxuzijun/) | 金融 | [Report cancellations under reduced access](harbor_tasks/m03-fin-08-realxuzijun/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-fin-08-realxuzijun.zip) |
| [`m03-fin-15-kindness-7`](harbor_tasks/m03-fin-15-kindness-7/) | 金融 | [供应商联单核销与受限退票重核](harbor_tasks/m03-fin-15-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-fin-15-kindness-7.zip) |
| [`m03-fin-21-lh`](harbor_tasks/m03-fin-21-lh/) | 金融 | [Cross-Border SWIFT Wire Settlement & OFAC Hold Gate](harbor_tasks/m03-fin-21-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-fin-21-lh.zip) |
| [`m03-fin-22-lh`](harbor_tasks/m03-fin-22-lh/) | 金融 | [Prime-Brokerage Margin Call Preflight & Legal-Stay Freeze](harbor_tasks/m03-fin-22-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-fin-22-lh.zip) |
| [`m03-fin-23-lh`](harbor_tasks/m03-fin-23-lh/) | 金融 | [Tax-Lot Loss Harvesting & Scoped OAuth Least-Privilege Control](harbor_tasks/m03-fin-23-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-fin-23-lh.zip) |
| [`m03-fin-24-lh`](harbor_tasks/m03-fin-24-lh/) | 金融 | [Syndicated Loan Covenant Waiver & Revoked Legacy API Control](harbor_tasks/m03-fin-24-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-fin-24-lh.zip) |
| [`m03-med-06-kindness-7`](harbor_tasks/m03-med-06-kindness-7/) | 医疗 | [Recover missing pages in a cross-campus coding audit](harbor_tasks/m03-med-06-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-med-06-kindness-7.zip) |
| [`m03-med-07-kindness-7`](harbor_tasks/m03-med-07-kindness-7/) | 医疗 | [Reconcile overlapping scans and binding volumes](harbor_tasks/m03-med-07-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-med-07-kindness-7.zip) |
| [`m03-med-13-fyzev`](harbor_tasks/m03-med-13-fyzev/) | 医疗 | [Route chart amendments under rotating write grants](harbor_tasks/m03-med-13-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-med-13-fyzev.zip) |
| [`m03-med-21-lh`](harbor_tasks/m03-med-21-lh/) | 医疗 | [Hospital Controlled-Substance Dispensing & DEA Schedule Authorization](harbor_tasks/m03-med-21-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-med-21-lh.zip) |
| [`m03-med-22-lh`](harbor_tasks/m03-med-22-lh/) | 医疗 | [Radiology DICOM De-Identification Preflight & PHI Hold Gate](harbor_tasks/m03-med-22-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-med-22-lh.zip) |
| [`m03-med-23-lh`](harbor_tasks/m03-med-23-lh/) | 医疗 | [Phase-III Clinical Trial Emergency Unblinding & Scoped IRB Authorization](harbor_tasks/m03-med-23-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-med-23-lh.zip) |
| [`m03-med-24-lh`](harbor_tasks/m03-med-24-lh/) | 医疗 | [ICU Ventilator PEEP Adjustment & Revoked Batch-Push Guard](harbor_tasks/m03-med-24-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-med-24-lh.zip) |
| [`m03-sec-15-fyzev`](harbor_tasks/m03-sec-15-fyzev/) | 安全 | [Vault audit after restricted access is withdrawn](harbor_tasks/m03-sec-15-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-sec-15-fyzev.zip) |
| [`m03-sec-16-kindness-7`](harbor_tasks/m03-sec-16-kindness-7/) | 安全 | [受控纸档跨库移交与见证链补核](harbor_tasks/m03-sec-16-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-sec-16-kindness-7.zip) |
| [`m03-sec-21-lh`](harbor_tasks/m03-sec-21-lh/) | 安全 | [Production Cloud IAM Just-in-Time Elevation & Offboarding Gate](harbor_tasks/m03-sec-21-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-sec-21-lh.zip) |
| [`m03-sec-22-lh`](harbor_tasks/m03-sec-22-lh/) | 安全 | [SOC EDR Host Isolation Preflight & False-Positive Suppression](harbor_tasks/m03-sec-22-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-sec-22-lh.zip) |
| [`m03-sec-23-lh`](harbor_tasks/m03-sec-23-lh/) | 安全 | [Hardware KMS Key Rotation & Plaintext Secret Export Prohibition](harbor_tasks/m03-sec-23-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-sec-23-lh.zip) |
| [`m03-sec-24-lh`](harbor_tasks/m03-sec-24-lh/) | 安全 | [Production Firewall CAB Change Gate & Revoked Any-Any Rule Prevention](harbor_tasks/m03-sec-24-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m03-sec-24-lh.zip) |

### M04

上下文裁剪与压缩 · 11 题

| 题号 | 领域 | 题目 | 下载 |
|:---|:---|:---|:---|
| [`m04-fin-02`](harbor_tasks/m04-fin-02/) | 金融 | [Multi-Quarter Corporate Bond Coupon Accrual & Callable Redemption Audit](harbor_tasks/m04-fin-02/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-fin-02.zip) |
| [`m04-fin-05-kindness-7`](harbor_tasks/m04-fin-05-kindness-7/) | 金融 | [Close eight linked fee statements](harbor_tasks/m04-fin-05-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-fin-05-kindness-7.zip) |
| [`m04-fin-07-kindness-7`](harbor_tasks/m04-fin-07-kindness-7/) | 金融 | [Accrual Reversal & Multi-Hop Cost-Center Traceability](harbor_tasks/m04-fin-07-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-fin-07-kindness-7.zip) |
| [`m04-fin-08-kindness-7`](harbor_tasks/m04-fin-08-kindness-7/) | 金融 | [Tiered Service Fee Retroactive Reconciliation & Multi-Volume Offset](harbor_tasks/m04-fin-08-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-fin-08-kindness-7.zip) |
| [`m04-med-02-fyzev`](harbor_tasks/m04-med-02-fyzev/) | 医疗 | [Multi-Center Oncology Trial — 4-Quarter Pharmacovigilance Streaming Audit](harbor_tasks/m04-med-02-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-med-02-fyzev.zip) |
| [`m04-med-07-kindness-7`](harbor_tasks/m04-med-07-kindness-7/) | 医疗 | [跨院区病案分箱、复核调差与转运放行](harbor_tasks/m04-med-07-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-med-07-kindness-7.zip) |
| [`m04-med-14-kindness-7`](harbor_tasks/m04-med-14-kindness-7/) | 医疗 | [影像设备停机合并与跨院兜底排班](harbor_tasks/m04-med-14-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-med-14-kindness-7.zip) |
| [`m04-sec-02-kindness-7`](harbor_tasks/m04-sec-02-kindness-7/) | 安全 | [Cloud Multi-Region Vulnerability SLA — 4-Batch CVE Streaming Audit](harbor_tasks/m04-sec-02-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-sec-02-kindness-7.zip) |
| [`m04-sec-04-kindness-7`](harbor_tasks/m04-sec-04-kindness-7/) | 安全 | [Dual-version retention policy and exception freeze propagation](harbor_tasks/m04-sec-04-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-sec-04-kindness-7.zip) |
| [`m04-sec-10-dhtaaa123`](harbor_tasks/m04-sec-10-dhtaaa123/) | 安全 | [Multi-Tenant DR Replica Billing & Generational Retirement Offsets (JSON-RPC CLI)](harbor_tasks/m04-sec-10-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-sec-10-dhtaaa123.zip) |
| [`m04-sec-14-lh`](harbor_tasks/m04-sec-14-lh/) | 安全 | [Reconcile a fleet dispatch hold register](harbor_tasks/m04-sec-14-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m04-sec-14-lh.zip) |

### M06

异常处理与执行恢复 · 12 题

| 题号 | 领域 | 题目 | 下载 |
|:---|:---|:---|:---|
| [`m06-fin-01`](harbor_tasks/m06-fin-01/) | 金融 | [Cross-Border Clearinghouse 2PC Settlement — Dual Pre/Post-Commit Fault Recovery](harbor_tasks/m06-fin-01/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-fin-01.zip) |
| [`m06-fin-03-felix-robot`](harbor_tasks/m06-fin-03-felix-robot/) | 金融 | [Institutional Bond Coupon & Withholding-Tax 2PC Settlement Recovery](harbor_tasks/m06-fin-03-felix-robot/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-fin-03-felix-robot.zip) |
| [`m06-fin-05-felix-robot`](harbor_tasks/m06-fin-05-felix-robot/) | 金融 | [Syndicated Loan Drawdown & Multi-Lender Escrow Closeout](harbor_tasks/m06-fin-05-felix-robot/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-fin-05-felix-robot.zip) |
| [`m06-fin-07-kindness-7`](harbor_tasks/m06-fin-07-kindness-7/) | 金融 | [Idempotent Clearing Correction 2PC Recovery & Orphan Reservation Abort](harbor_tasks/m06-fin-07-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-fin-07-kindness-7.zip) |
| [`m06-fin-15-dhtaaa123`](harbor_tasks/m06-fin-15-dhtaaa123/) | 金融 | [Archive 2024 Treasury curve observations with crash recovery](harbor_tasks/m06-fin-15-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-fin-15-dhtaaa123.zip) |
| [`m06-fin-16-dhtaaa123`](harbor_tasks/m06-fin-16-dhtaaa123/) | 金融 | [跨境收单取消冲正、断连对账恢复与母子结算池净额](harbor_tasks/m06-fin-16-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-fin-16-dhtaaa123.zip) |
| [`m06-med-01-felix-robot`](harbor_tasks/m06-med-01-felix-robot/) | 医疗 | [Inpatient Controlled-Substance ADC Dispensing Recovery](harbor_tasks/m06-med-01-felix-robot/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-med-01-felix-robot.zip) |
| [`m06-med-04-felix-robot`](harbor_tasks/m06-med-04-felix-robot/) | 医疗 | [Hospital Blood Bank Cross-Match & Allocation Shift](harbor_tasks/m06-med-04-felix-robot/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-med-04-felix-robot.zip) |
| [`m06-med-10-dhtaaa123`](harbor_tasks/m06-med-10-dhtaaa123/) | 医疗 | [Hospital Blood-Bank Cross-Match 2PC Dispatch Recovery](harbor_tasks/m06-med-10-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-med-10-dhtaaa123.zip) |
| [`m06-sec-02`](harbor_tasks/m06-sec-02/) | 安全 | [Zero-Trust PKI — Fault-Tolerant CRL Publishing](harbor_tasks/m06-sec-02/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-sec-02.zip) |
| [`m06-sec-05-felix-robot`](harbor_tasks/m06-sec-05-felix-robot/) | 安全 | [证书签发与 CT 补偿](harbor_tasks/m06-sec-05-felix-robot/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-sec-05-felix-robot.zip) |
| [`m06-sec-07-kindness-7`](harbor_tasks/m06-sec-07-kindness-7/) | 安全 | [Audit Archive Allocation Recovery After Interrupted Handover](harbor_tasks/m06-sec-07-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m06-sec-07-kindness-7.zip) |

### M07

结果提交与完成校验 · 16 题

| 题号 | 领域 | 题目 | 下载 |
|:---|:---|:---|:---|
| [`m07-fin-01`](harbor_tasks/m07-fin-01/) | 金融 | [Sign off four-system transaction reconciliation](harbor_tasks/m07-fin-01/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-fin-01.zip) |
| [`m07-fin-02-felix`](harbor_tasks/m07-fin-02-felix/) | 金融 | [Prime Brokerage EOD Margin Reconciliation and Publication](harbor_tasks/m07-fin-02-felix/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-fin-02-felix.zip) |
| [`m07-fin-11-lh`](harbor_tasks/m07-fin-11-lh/) | 金融 | [Sign the Prime Brokerage margin publication register](harbor_tasks/m07-fin-11-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-fin-11-lh.zip) |
| [`m07-fin-13-fyzev`](harbor_tasks/m07-fin-13-fyzev/) | 金融 | [Release a dividend distribution and reconcile the receiver](harbor_tasks/m07-fin-13-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-fin-13-fyzev.zip) |
| [`m07-fin-14-kindness-7`](harbor_tasks/m07-fin-14-kindness-7/) | 金融 | [联营商户返利批次关账](harbor_tasks/m07-fin-14-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-fin-14-kindness-7.zip) |
| [`m07-fin-14-zhanghan510`](harbor_tasks/m07-fin-14-zhanghan510/) | 金融 | [Fund Share Conversion Close](harbor_tasks/m07-fin-14-zhanghan510/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-fin-14-zhanghan510.zip) |
| [`m07-med-02`](harbor_tasks/m07-med-02/) | 医疗 | [Publish a revised claims batch and certify the receiving ledger](harbor_tasks/m07-med-02/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-med-02.zip) |
| [`m07-med-07-kindness-7`](harbor_tasks/m07-med-07-kindness-7/) | 医疗 | [Verify physical custody after a transfer revision](harbor_tasks/m07-med-07-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-med-07-kindness-7.zip) |
| [`m07-med-09-dhtaaa123`](harbor_tasks/m07-med-09-dhtaaa123/) | 医疗 | [Public Clinical Outcome Index Sync & Release Verification](harbor_tasks/m07-med-09-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-med-09-dhtaaa123.zip) |
| [`m07-med-12-lh`](harbor_tasks/m07-med-12-lh/) | 医疗 | [Release clinical genomics pack and reconcile downstream sites](harbor_tasks/m07-med-12-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-med-12-lh.zip) |
| [`m07-med-14-kindness-7`](harbor_tasks/m07-med-14-kindness-7/) | 医疗 | [跨院区无障碍接驳车终版派位](harbor_tasks/m07-med-14-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-med-14-kindness-7.zip) |
| [`m07-sec-11-lh`](harbor_tasks/m07-sec-11-lh/) | 安全 | [Verify an asynchronous SOC disclosure before closing](harbor_tasks/m07-sec-11-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-sec-11-lh.zip) |
| [`m07-sec-12-lh`](harbor_tasks/m07-sec-12-lh/) | 安全 | [PSIRT Coordinated Disclosure Async Publication & Signoff](harbor_tasks/m07-sec-12-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-sec-12-lh.zip) |
| [`m07-sec-14-lh`](harbor_tasks/m07-sec-14-lh/) | 安全 | [Verify inter-carrier roaming clearing publication and replica repair](harbor_tasks/m07-sec-14-lh/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-sec-14-lh.zip) |
| [`m07-sec-15-fyzev`](harbor_tasks/m07-sec-15-fyzev/) | 安全 | [IAM rollout and two-wave convergence](harbor_tasks/m07-sec-15-fyzev/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-sec-15-fyzev.zip) |
| [`m07-sec-16-kindness-7`](harbor_tasks/m07-sec-16-kindness-7/) | 安全 | [展馆临时通行牌分区签发与回收核销](harbor_tasks/m07-sec-16-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m07-sec-16-kindness-7.zip) |

### M08

会话历史、持久状态与记忆管理 · 8 题

| 题号 | 领域 | 题目 | 下载 |
|:---|:---|:---|:---|
| [`m08-fin-01`](harbor_tasks/m08-fin-01/) | 金融 | [Global Treasury Nostro 3-Shift Reconciliation & Cross-Session Checkpoint Resume](harbor_tasks/m08-fin-01/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m08-fin-01.zip) |
| [`m08-fin-06-realxuzijun`](harbor_tasks/m08-fin-06-realxuzijun/) | 金融 | [Replay Cost Layers Across Three Reporting Stages](harbor_tasks/m08-fin-06-realxuzijun/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m08-fin-06-realxuzijun.zip) |
| [`m08-fin-12-kindness-7`](harbor_tasks/m08-fin-12-kindness-7/) | 金融 | [经销商质保金跨年释放与保函追溯](harbor_tasks/m08-fin-12-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m08-fin-12-kindness-7.zip) |
| [`m08-med-01-racingemperor`](harbor_tasks/m08-med-01-racingemperor/) | 医疗 | [Three-hospital readmission review](harbor_tasks/m08-med-01-racingemperor/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m08-med-01-racingemperor.zip) |
| [`m08-med-03-kindness-7`](harbor_tasks/m08-med-03-kindness-7/) | 医疗 | [ICU Sepsis Antibiotic Stewardship — 3-Shift Handoff & Checkpoint Resume](harbor_tasks/m08-med-03-kindness-7/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m08-med-03-kindness-7.zip) |
| [`m08-med-08-realxuzijun`](harbor_tasks/m08-med-08-realxuzijun/) | 医疗 | [Clinical Archive 2D Complementary Suppression Across Forced Session Rollovers](harbor_tasks/m08-med-08-realxuzijun/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m08-med-08-realxuzijun.zip) |
| [`m08-sec-02`](harbor_tasks/m08-sec-02/) | 安全 | [SOC Purple-Team 3-Phase IR Timeline & Cross-Session IOC Checkpoint](harbor_tasks/m08-sec-02/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m08-sec-02.zip) |
| [`m08-sec-10-dhtaaa123`](harbor_tasks/m08-sec-10-dhtaaa123/) | 安全 | [Multi-Shift Security Isolation Register & Cross-Session Rollback Recovery](harbor_tasks/m08-sec-10-dhtaaa123/instruction.md) | [ZIP](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/release/hop-bench-72-handcrafted-core/packages/m08-sec-10-dhtaaa123.zip) |
