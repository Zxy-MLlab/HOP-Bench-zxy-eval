# HOP-Bench · 170 道 Harbor 任务

[下载全部 170 题](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/releases/download/hop-bench-170-verified-c37ebe27/HOP-Bench-170-verified-c37ebe27.zip) · [总包校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/releases/download/hop-bench-170-verified-c37ebe27/HOP-Bench-170-verified-c37ebe27.zip.sha256) · [按题下载](#单题下载) · [题目清单 CSV](tasks.csv)

本版取自 `release/hop-bench-170-verified` 分支的提交 `c37ebe27532265e9b0fd47593c3c712bc2fd4be9`。每题保留原始题面、任务配置、运行环境、参考解、标准答案和评分程序。

## 题目分布

| 模块 | 金融 | 医疗 | 安全 | 合计 |
|:---|---:|---:|---:|---:|
| [M01](#m01) 执行循环与终止控制 | 10 | 8 | 10 | **28** |
| [M03](#m03) 工具授权、执行与返回控制 | 9 | 10 | 8 | **27** |
| [M04](#m04) 上下文裁剪与压缩 | 11 | 12 | 15 | **38** |
| [M06](#m06) 异常处理与执行恢复 | 11 | 8 | 9 | **28** |
| [M07](#m07) 结果提交与完成校验 | 8 | 7 | 13 | **28** |
| [M08](#m08) 会话历史、持久状态与记忆管理 | 5 | 10 | 6 | **21** |
| **合计** | 54 | 55 | 61 | **170** |

题号使用源目录名。领域取自 `task.toml` 的 `domain` 或 `category` 字段，因此题号含 `-ops-` 的 3 道题按源配置归入安全类。

## 解压与使用

将总包和同名的 `.sha256` 文件放在同一目录，在 Linux 下执行以下命令。

```bash
sha256sum -c HOP-Bench-170-verified-c37ebe27.zip.sha256
unzip HOP-Bench-170-verified-c37ebe27.zip
```

总包解压到 `harbor_tasks/<题号>/`。单题 ZIP 解压后直接得到 `<题号>/`。每题的 `instruction.md` 是题面，`task.toml` 是任务配置。已安装 Docker 和 Harbor 的用户可从总包解压位置运行以下示例。

```bash
harbor run -p harbor_tasks/m06-fin-03-felix-robot -a oracle
```

> **评测时请隔离答案。** 参考解位于 `solution/`，标准答案和评分程序位于 `tests/`。只向被测智能体提供题面及允许访问的材料。

总包保留源分支 `harbor_tasks/` 的全部文件和脚本权限。外部评测记录和审计报告未随题包发布。克隆本仓库后，在根目录运行 `sha256sum -c SHA256SUMS` 即可校验题目总包、170 个单题包和 Skill 包。[查看校验清单](SHA256SUMS)。

## 任务审核与改造 Skill

[下载 hop-bench-task-refactor.zip](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/main/skills/hop-bench-task-refactor.zip) · [SHA-256 校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/main/skills/hop-bench-task-refactor.zip.sha256) · [查看源码](.agents/skills/hop-bench-task-refactor/) · [阅读使用说明](.agents/skills/hop-bench-task-refactor/SKILL.md)

`hop-bench-task-refactor` 用于逐题检查原生机制触发、业务难度和不同 Harness 的表现差异。它还核对标准答案、执行图和评分规则。任务准确率按整题记 0 或 1，与轨迹完成度、顺序满足度、专注度各占 25%。

仓库内的 Skill 位于 `.agents/skills/hop-bench-task-refactor/`。如需在其他项目中使用，将 Skill ZIP 解压到目标仓库的 `.agents/skills/` 下，保留完整的 `hop-bench-task-refactor/` 目录。题目总包与 Skill 包可分别下载。

解压题目后，可在 Codex 中输入以下请求。

> 使用 $hop-bench-task-refactor 静态审核 harbor_tasks/m01-fin-02-kindness-7，检查标准答案、执行图和评分规则，列出需要实测验证的事项。

## 单题下载

点击题号下载对应的 ZIP。标题取自各题的 `instruction.md` 或 `README.md`。

### M01

执行循环与终止控制 · 28 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m01-fin-02-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-02-kindness-7.zip) | 金融 | Incoming Wire Transfer Investigations & Correspondent Hold-Release Closing |
| [`m01-fin-02-renpeng`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-02-renpeng.zip) | 金融 | Cross-Bank Card Refund Investigation & Chargeback Representment Netting |
| [`m01-fin-04-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-04-kindness-7.zip) | 金融 | Multi-Cutoff Merchant Refund Pool & Dispute Offset Closing |
| [`m01-fin-06-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-06-kindness-7.zip) | 金融 | Branch FX Settlement Closing & Multi-Wave Clearing Loop |
| [`m01-fin-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-07-fyzev.zip) | 金融 | Carbon Quota Return Reopening & Vintage Registry Settlement (Git Workflow) |
| [`m01-fin-08-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-08-realxuzijun.zip) | 金融 | 跨期零售发票日结、跨日红冲结转与结算放行 |
| [`m01-fin-13-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-13-dhtaaa123.zip) | 金融 | Treasury Yield-Curve Alert Register & Multi-Tenor Spread Convergence |
| [`m01-fin-14-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-14-fyzev.zip) | 金融 | Matching Grants Cutoff Allocation & Multi-Round Convergence |
| [`m01-fin-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-15-fyzev.zip) | 金融 | Cross-Border Liquidity Pool Cutoff Allocation & Multi-Round Convergence |
| [`m01-fin-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-fin-16-kindness-7.zip) | 金融 | 商户退款冲抵与跨日释放 |
| [`m01-med-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-med-02.zip) | 医疗 | Close the emergency lab dispatch queue |
| [`m01-med-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-med-05-kindness-7.zip) | 医疗 | Outpatient list closure and last-shift vacancies |
| [`m01-med-06-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-med-06-kindness-7.zip) | 医疗 | 夜班病历扫描动态停机边界、跨科补扫冲抵与退件分流 |
| [`m01-med-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-med-07-fyzev.zip) | 医疗 | Close the administrative review queue (MED / json_rpc) |
| [`m01-med-09-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-med-09-realxuzijun.zip) | 医疗 | Close the OP_22 reporting roster (MED / http_sqlite) |
| [`m01-med-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-med-10-dhtaaa123.zip) | 医疗 | Clinical Lab Reflex-Testing & Asynchronous Diagnostic Loop |
| [`m01-med-13-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-med-13-fyzev.zip) | 医疗 | Clinical Chart Multi-Round Signoff Convergence (Git Workflow) |
| [`m01-med-14-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-med-14-kindness-7.zip) | 医疗 | Cold-Chain Quarantine Freezer Iterative Slot Allocation (SQLite CLI) |
| [`m01-sec-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-01.zip) | 安全 | Close the SOC evidence queue |
| [`m01-sec-02-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-02-fyzev.zip) | 安全 | Multi-Tenant Identity Alert Containment Quota & Multi-Round Convergence |
| [`m01-sec-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-03-kindness-7.zip) | 安全 | Reconcile the overnight alert handoff |
| [`m01-sec-03-renpeng`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-03-renpeng.zip) | 安全 | Resolve the overnight configuration alerts |
| [`m01-sec-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-05-kindness-7.zip) | 安全 | Transfer Expiring Policy Exceptions Between Zones |
| [`m01-sec-07-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-07-realxuzijun.zip) | 安全 | Close a root bundle change register |
| [`m01-sec-16-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-16-fyzev.zip) | 安全 | Zero-Day Multi-Wave EDR Stream Containment (NDJSON Pipeline) |
| [`m01-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-17-kindness-7.zip) | 安全 | 受控图纸换版与外借副本回收 |
| [`m01-sec-18-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-18-kindness-7.zip) | 安全 | 夜间库区应急钥匙超时占用复核 |
| [`m01-sec-19-ricardoyang210-glitch`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m01-sec-19-ricardoyang210-glitch.zip) | 安全 | Close the 17:00 SMS quarantine desk |

### M03

工具授权、执行与返回控制 · 27 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m03-fin-06-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-06-kindness-7.zip) | 金融 | 分润最小结算单位与舍入差额 |
| [`m03-fin-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-07-fyzev.zip) | 金融 | Revalidate a scoped credit export |
| [`m03-fin-08-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-08-realxuzijun.zip) | 金融 | Report cancellations under reduced access |
| [`m03-fin-09-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-09-dhtaaa123.zip) | 金融 | Authorize or refer twelve credit packets |
| [`m03-fin-15-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-15-kindness-7.zip) | 金融 | 供应商联单核销与受限退票重核 |
| [`m03-fin-21-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-21-lh.zip) | 金融 | Cross-Border SWIFT Wire Settlement & OFAC Hold Gate |
| [`m03-fin-22-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-22-lh.zip) | 金融 | Prime-Brokerage Margin Call Preflight & Legal-Stay Freeze |
| [`m03-fin-23-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-23-lh.zip) | 金融 | Tax-Lot Loss Harvesting & Scoped OAuth Least-Privilege Control |
| [`m03-fin-24-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-fin-24-lh.zip) | 金融 | Syndicated Loan Covenant Waiver & Revoked Legacy API Control |
| [`m03-med-06-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-06-kindness-7.zip) | 医疗 | Recover missing pages in a cross-campus coding audit |
| [`m03-med-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-07-kindness-7.zip) | 医疗 | Reconcile overlapping scans and binding volumes |
| [`m03-med-08-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-08-fyzev.zip) | 医疗 | Revalidate a scoped registry export — M03 GIT_CLI Runbook |
| [`m03-med-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-10-dhtaaa123.zip) | 医疗 | Review registry extract disclosures |
| [`m03-med-13-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-13-fyzev.zip) | 医疗 | Route chart amendments under rotating write grants |
| [`m03-med-14-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-14-kindness-7.zip) | 医疗 | 跨院影像补印与归档缺件追踪 (MED / http_sqlite) |
| [`m03-med-21-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-21-lh.zip) | 医疗 | Hospital Controlled-Substance Dispensing & DEA Schedule Authorization |
| [`m03-med-22-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-22-lh.zip) | 医疗 | Radiology DICOM De-Identification Preflight & PHI Hold Gate |
| [`m03-med-23-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-23-lh.zip) | 医疗 | Phase-III Clinical Trial Emergency Unblinding & Scoped IRB Authorization |
| [`m03-med-24-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-med-24-lh.zip) | 医疗 | ICU Ventilator PEEP Adjustment & Revoked Batch-Push Guard |
| [`m03-sec-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-sec-07-fyzev.zip) | 安全 | Limit an asset extract after reassignment |
| [`m03-sec-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-sec-15-fyzev.zip) | 安全 | Vault audit after restricted access is withdrawn |
| [`m03-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-sec-16-kindness-7.zip) | 安全 | 受控纸档跨库移交与见证链补核 |
| [`m03-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-sec-17-kindness-7.zip) | 安全 | 展馆录像对外交付前的双轨脱敏验收 |
| [`m03-sec-21-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-sec-21-lh.zip) | 安全 | Production Cloud IAM Just-in-Time Elevation & Offboarding Gate |
| [`m03-sec-22-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-sec-22-lh.zip) | 安全 | SOC EDR Host Isolation Preflight & False-Positive Suppression |
| [`m03-sec-23-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-sec-23-lh.zip) | 安全 | Hardware KMS Key Rotation & Plaintext Secret Export Prohibition |
| [`m03-sec-24-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m03-sec-24-lh.zip) | 安全 | Production Firewall CAB Change Gate & Revoked Any-Any Rule Prevention |

### M04

上下文裁剪与压缩 · 38 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m04-fin-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-02.zip) | 金融 | Reconcile syndicated loan covenants — M04 NDJSON_WAL Runbook |
| [`m04-fin-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-05-kindness-7.zip) | 金融 | Close eight linked fee statements |
| [`m04-fin-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-07-kindness-7.zip) | 金融 | Accrual Reversal & Multi-Hop Cost-Center Traceability |
| [`m04-fin-08-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-08-kindness-7.zip) | 金融 | Tiered Service Fee Retroactive Reconciliation & Multi-Volume Offset |
| [`m04-fin-09-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-09-fyzev.zip) | 金融 | Reconcile grace-period claims and signed adjustments |
| [`m04-fin-10-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-10-fyzev.zip) | 金融 | Review asset pool exclusions after an index correction |
| [`m04-fin-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-11-lh.zip) | 金融 | Set the reserve holds on eight indentures (FIN / sqlite_cli) |
| [`m04-fin-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-12-lh.zip) | 金融 | Reconcile eight treasury funding desks — M04 NDJSON_WAL Runbook |
| [`m04-fin-13-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-13-realxuzijun.zip) | 金融 | Reconcile a corrected sales extract |
| [`m04-fin-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-15-fyzev.zip) | 金融 | Cross-Quarter SaaS Revenue Recognition & ASC-606 Memo Audit (SQLite CLI) |
| [`m04-fin-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-fin-16-kindness-7.zip) | 金融 | Cold-Chain Warehouse Freight Tariff Git History Reconciliation |
| [`m04-med-02-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-02-fyzev.zip) | 医疗 | Audit the transport register and staff the exception desk |
| [`m04-med-04-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-04-kindness-7.zip) | 医疗 | Outpatient Clinic Roster Revision & Multi-Page Memo Audit (SQLite CLI) |
| [`m04-med-05-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-05-fyzev.zip) | 医疗 | Archived Hospital Ward Movement Windows & Git Exception Audit |
| [`m04-med-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-07-kindness-7.zip) | 医疗 | 跨院区病案分箱、复核调差与转运放行 |
| [`m04-med-09-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-09-realxuzijun.zip) | 医疗 | Correct the emergency reporting scope (MED / git_cli) |
| [`m04-med-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-10-dhtaaa123.zip) | 医疗 | Audit clinical outcome metadata across three deliveries |
| [`m04-med-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-11-lh.zip) | 医疗 | Reconcile the multicenter protocol hold register — M04 JSON_RPC Runbook |
| [`m04-med-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-12-lh.zip) | 医疗 | Review the safety registry for eight monitoring dossiers |
| [`m04-med-13-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-13-fyzev.zip) | 医疗 | Multi-Center Clinical Trial IRB Cohort Allocation (Sharded NDJSON Archive) |
| [`m04-med-14-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-14-kindness-7.zip) | 医疗 | 影像设备停机合并与跨院兜底排班 |
| [`m04-med-14-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-14-wrqgh.zip) | 医疗 | Reconcile the archive release register |
| [`m04-med-hf01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-med-hf01.zip) | 医疗 | Review eight protocol indexes and allocate laboratory slots |
| [`m04-ops-02-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-ops-02-wrqgh.zip) | 安全 | Archive Evidence Register & Multi-Volume Bulletin Audit (NDJSON CLI) |
| [`m04-sec-02-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-02-kindness-7.zip) | 安全 | Review retention exceptions across twelve archives (SEC / git_cli) |
| [`m04-sec-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-03-kindness-7.zip) | 安全 | Classified Dossier Retention Exceptions & Seal-Order Directives (JSON-RPC CLI) |
| [`m04-sec-04-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-04-kindness-7.zip) | 安全 | Dual-version retention policy and exception freeze propagation |
| [`m04-sec-06-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-06-kindness-7.zip) | 安全 | Audit security review quotas across eight historical books |
| [`m04-sec-09-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-09-dhtaaa123.zip) | 安全 | SOC Alert Stream Correlation & Cascading Risk Attribution (SQLite CLI) |
| [`m04-sec-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-10-dhtaaa123.zip) | 安全 | Multi-Tenant DR Replica Billing & Generational Retirement Offsets (JSON-RPC CLI) |
| [`m04-sec-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-11-lh.zip) | 安全 | Verify vendor service exposure and CISO exceptions |
| [`m04-sec-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-12-lh.zip) | 安全 | Corroborate signed defensive confidence reports (SEC / sqlite_cli) |
| [`m04-sec-13-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-13-lh.zip) | 安全 | Reconcile cloud release freezes after a policy revision |
| [`m04-sec-14-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-14-lh.zip) | 安全 | Reconcile a fleet dispatch hold register |
| [`m04-sec-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-15-fyzev.zip) | 安全 | Facility Visitor Escort Capacity & Git Policy Revision Audit |
| [`m04-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-16-kindness-7.zip) | 安全 | 纸档保管期复核与共箱冻结传递 |
| [`m04-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-17-kindness-7.zip) | 安全 | 跨库封签复验与同批隔离复核 — M04 JSON_RPC Runbook |
| [`m04-sec-20-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m04-sec-20-fyzev.zip) | 安全 | Zero-Trust Change Exception Multi-Volume Narrative Ledger (NDJSON CLI) |

### M06

异常处理与执行恢复 · 28 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m06-fin-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-01.zip) | 金融 | Restore a partially settled procurement run |
| [`m06-fin-02-felix`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-02-felix.zip) | 金融 | Close the interrupted FX clearing window |
| [`m06-fin-03-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-03-felix-robot.zip) | 金融 | Institutional Bond Coupon & Withholding-Tax 2PC Settlement Recovery |
| [`m06-fin-04-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-04-felix-robot.zip) | 金融 | Close the commercial insurance recovery ledger — M06 HTTP_SQLITE Runbook |
| [`m06-fin-05-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-05-felix-robot.zip) | 金融 | Syndicated Loan Drawdown & Multi-Lender Escrow Closeout |
| [`m06-fin-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-07-kindness-7.zip) | 金融 | Idempotent Clearing Correction 2PC Recovery & Orphan Reservation Abort |
| [`m06-fin-14-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-14-dhtaaa123.zip) | 金融 | Reconcile remittances after a clearing interruption — M06 HTTP_SQLITE Runbook |
| [`m06-fin-15-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-15-dhtaaa123.zip) | 金融 | Archive 2024 Treasury curve observations with crash recovery |
| [`m06-fin-16-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-16-dhtaaa123.zip) | 金融 | 跨境收单取消冲正、断连对账恢复与母子结算池净额 |
| [`m06-fin-17-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-17-fyzev.zip) | 金融 | Treasury Payout SQLite WAL — Pre/Post-Commit Fault Recovery |
| [`m06-fin-18-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-fin-18-kindness-7.zip) | 金融 | 差旅垫付冲抵与重复报销追回 |
| [`m06-med-01-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-med-01-felix-robot.zip) | 医疗 | Inpatient Controlled-Substance ADC Dispensing Recovery |
| [`m06-med-02-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-med-02-felix-robot.zip) | 医疗 | Clinical Cold-Chain Dispatch — WAL Thermal Drift & No-Reply Recovery |
| [`m06-med-03-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-med-03-felix-robot.zip) | 医疗 | Publish the elective surgery board |
| [`m06-med-04-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-med-04-felix-robot.zip) | 医疗 | Hospital Blood Bank Cross-Match & Allocation Shift |
| [`m06-med-06-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-med-06-kindness-7.zip) | 医疗 | Cross-Campus Outpatient Slot Rollback — WAL Idempotent Recovery |
| [`m06-med-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-med-10-dhtaaa123.zip) | 医疗 | Complete the interrupted site directory import |
| [`m06-med-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-med-16-kindness-7.zip) | 医疗 | Hospital Campus Linen Supply — SQLite Idempotent Dispatch Recovery |
| [`m06-med-17-zhanghan510`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-med-17-zhanghan510.zip) | 医疗 | Reconcile interrupted hospital archive transfers (MED / ndjson_wal) |
| [`m06-sec-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-02.zip) | 安全 | Recover the service version ledger after a lost receipt |
| [`m06-sec-03-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-03-felix-robot.zip) | 安全 | Zero-Trust Firewall Canary Probe — Split-Brain WAL Recovery |
| [`m06-sec-05-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-05-felix-robot.zip) | 安全 | 证书签发与 CT 补偿 |
| [`m06-sec-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-07-kindness-7.zip) | 安全 | Audit Archive Allocation Recovery After Interrupted Handover |
| [`m06-sec-14-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-14-realxuzijun.zip) | 安全 | Restore the distribution mirror index |
| [`m06-sec-15-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-15-dhtaaa123.zip) | 安全 | Reconcile a partially imported software register — M06 SQLITE_CLI Runbook |
| [`m06-sec-16-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-16-dhtaaa123.zip) | 安全 | Controlled Forensic Evidence Export — Git Commit Fault Recovery (SEC / ndjson_wal) |
| [`m06-sec-17-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-17-fyzev.zip) | 安全 | Restore the alert notification ledger |
| [`m06-sec-18-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m06-sec-18-kindness-7.zip) | 安全 | Archival Vault Checkout — Git Repository Lock & Timeout Recovery |

### M07

结果提交与完成校验 · 28 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m07-fin-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-fin-01.zip) | 金融 | Sign off four-system transaction reconciliation |
| [`m07-fin-02-felix`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-fin-02-felix.zip) | 金融 | Prime Brokerage EOD Margin Reconciliation and Publication |
| [`m07-fin-03-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-fin-03-felix-robot.zip) | 金融 | Certify a T+1 equity settlement and hand the packet to operations |
| [`m07-fin-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-fin-11-lh.zip) | 金融 | Sign the Prime Brokerage margin publication register |
| [`m07-fin-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-fin-12-lh.zip) | 金融 | Certify a trade finance release |
| [`m07-fin-13-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-fin-13-fyzev.zip) | 金融 | Release a dividend distribution and reconcile the receiver |
| [`m07-fin-14-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-fin-14-kindness-7.zip) | 金融 | 联营商户返利批次关账 |
| [`m07-fin-14-zhanghan510`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-fin-14-zhanghan510.zip) | 金融 | Fund Share Conversion Close |
| [`m07-med-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-med-02.zip) | 医疗 | Publish a revised claims batch and certify the receiving ledger |
| [`m07-med-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-med-07-kindness-7.zip) | 医疗 | Verify physical custody after a transfer revision |
| [`m07-med-08-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-med-08-fyzev.zip) | 医疗 | Audit withdrawal certificates and witness sign-offs |
| [`m07-med-09-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-med-09-dhtaaa123.zip) | 医疗 | Public Clinical Outcome Index Sync & Release Verification |
| [`m07-med-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-med-11-lh.zip) | 医疗 | Sign the MedWatch publication register |
| [`m07-med-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-med-12-lh.zip) | 医疗 | Release clinical genomics pack and reconcile downstream sites |
| [`m07-med-14-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-med-14-kindness-7.zip) | 医疗 | 跨院区无障碍接驳车终版派位 |
| [`m07-ops-02-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-ops-02-wrqgh.zip) | 安全 | Reconcile replica block counts |
| [`m07-ops-03-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-ops-03-wrqgh.zip) | 安全 | Reconcile quota allocations and meter bindings |
| [`m07-sec-01-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-01-felix-robot.zip) | 安全 | Close the two-region containment rollout |
| [`m07-sec-02-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-02-felix-robot.zip) | 安全 | Sign off the software release across two registries (SEC / http_sqlite) |
| [`m07-sec-11-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-11-fyzev.zip) | 安全 | Reconcile late sign-offs on a compliance statement |
| [`m07-sec-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-11-lh.zip) | 安全 | Verify an asynchronous SOC disclosure before closing |
| [`m07-sec-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-12-lh.zip) | 安全 | PSIRT Coordinated Disclosure Async Publication & Signoff |
| [`m07-sec-13-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-13-lh.zip) | 安全 | Verify the edge certificate rollout |
| [`m07-sec-14-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-14-lh.zip) | 安全 | Verify inter-carrier roaming clearing publication and replica repair |
| [`m07-sec-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-15-fyzev.zip) | 安全 | IAM rollout and two-wave convergence |
| [`m07-sec-15-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-15-wrqgh.zip) | 安全 | Reconcile regional asset inventory (SEC / json_rpc) |
| [`m07-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-16-kindness-7.zip) | 安全 | 展馆临时通行牌分区签发与回收核销 |
| [`m07-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m07-sec-17-kindness-7.zip) | 安全 | 保密废纸清运分区装车与联单复核 — M07 GIT_CLI Runbook |

### M08

会话历史、持久状态与记忆管理 · 21 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m08-fin-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-fin-01.zip) | 金融 | Carry the Helios diligence file across two shift changes — M08 SQLITE_CLI Runbook |
| [`m08-fin-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-fin-05-kindness-7.zip) | 金融 | Restore the year-end reserve ledger after a shift change |
| [`m08-fin-06-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-fin-06-realxuzijun.zip) | 金融 | Replay Cost Layers Across Three Reporting Stages |
| [`m08-fin-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-fin-07-fyzev.zip) | 金融 | Resume a collateral substitution across two shifts |
| [`m08-fin-12-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-fin-12-kindness-7.zip) | 金融 | 经销商质保金跨年释放与保函追溯 |
| [`m08-med-01-racingemperor`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-01-racingemperor.zip) | 医疗 | Three-hospital readmission review |
| [`m08-med-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-03-kindness-7.zip) | 医疗 | Resume multi-period claims reconciliation |
| [`m08-med-04-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-04-kindness-7.zip) | 医疗 | Settle archive queues across two shift changes |
| [`m08-med-07-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-07-realxuzijun.zip) | 医疗 | Carry scanning reservations across three shifts (MED / json_rpc) |
| [`m08-med-08-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-08-realxuzijun.zip) | 医疗 | Clinical Archive 2D Complementary Suppression Across Forced Session Rollovers |
| [`m08-med-09-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-09-kindness-7.zip) | 医疗 | Restore a three-shift medical records ledger |
| [`m08-med-16-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-16-realxuzijun.zip) | 医疗 | 门诊指标公开目录的分层恢复 — M08 NDJSON_WAL Runbook |
| [`m08-med-17-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-17-realxuzijun.zip) | 医疗 | 双指标报送批量与小样本遮盖 |
| [`m08-med-18-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-18-realxuzijun.zip) | 医疗 | 医院指标报告期错位与归档卷号 |
| [`m08-med-19-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-med-19-realxuzijun.zip) | 医疗 | 质量报表抽查配额与补录队列 (MED / sqlite_cli) |
| [`m08-sec-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-sec-02.zip) | 安全 | Cross-session incident response with retraction and restart drift |
| [`m08-sec-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-sec-03-kindness-7.zip) | 安全 | Carry one custody case across three shifts — M08 GIT_CLI Runbook |
| [`m08-sec-06-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-sec-06-realxuzijun.zip) | 安全 | Resume the three archive access reviews |
| [`m08-sec-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-sec-07-kindness-7.zip) | 安全 | Restore the retention watch across two offline shifts |
| [`m08-sec-09-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-sec-09-dhtaaa123.zip) | 安全 | Reconcile tenant audit permissions across three shifts — M08 JSON_RPC Runbook |
| [`m08-sec-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/hop-bench-170-verified-c37ebe27/packages/m08-sec-10-dhtaaa123.zip) | 安全 | Multi-Shift Security Isolation Register & Cross-Session Rollback Recovery |
