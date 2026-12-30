# HOP-Bench · 180 道统一 L3/L4 审计任务集

本分支收录去重整理后的 **180 道完整 Harbor 1.1 任务**，覆盖 M01、M03、M04、M06、M07 和 M08 全部六个目标模块。
相较合并初版 185 题：对 10 组 `m01-fin-*` / `m01-fin-*-v3` 重号对完成逐题甄别——其中 **5 组完全独立的新题**重新编号为 `m01-fin-17..21-*`，**5 组同题升级版**保留更强的 `-v3` 并移除了旧版 3 轮副本。

## 题目分布（按模块 × 领域）

| 模块 | 金融 (`fin`) | 医疗 (`med`) | 安全 (`sec`) | 运维 (`ops`) | 合计 |
|:---|---:|---:|---:|---:|---:|
| [M01](#m01) 执行循环、继续与终止控制 | 15 | 8 | 10 | 0 | **33** |
| [M03](#m03) 工具授权、执行与返回控制 | 10 | 10 | 8 | 0 | **28** |
| [M04](#m04) 上下文裁剪与压缩 | 11 | 12 | 14 | 1 | **38** |
| [M06](#m06) 异常处理与执行恢复 | 11 | 8 | 9 | 1 | **29** |
| [M07](#m07) 结果提交与完成校验 | 8 | 10 | 11 | 2 | **31** |
| [M08](#m08) 会话历史、持久状态与记忆管理 | 5 | 10 | 6 | 0 | **21** |
| **合计** | **60** | **58** | **58** | **4** | **180** |

## 校验与清单

- 完整题目清单：[tasks.csv](tasks.csv)（180 行）
- 全量文件校验：`sha256sum -c SHA256SUMS`（[SHA256SUMS](SHA256SUMS)）

## 单题目录

### M01

执行循环、继续与终止控制 · 33 题

| 题号 | 领域 | 题目 |
|:---|:---|:---|
| [`m01-fin-02-kindness-7`](harbor_tasks/m01-fin-02-kindness-7/) | 金融 | [Desk Assignment: 10-Year Sovereign Issuance (`SOV-2026-10Y-04`)](harbor_tasks/m01-fin-02-kindness-7/instruction.md) |
| [`m01-fin-02-renpeng`](harbor_tasks/m01-fin-02-renpeng/) | 金融 | [COMMODITY FUTURES MARGIN-POOL REBALANCING RUNBOOK (`CMX-POOL-2026-Q4`)](harbor_tasks/m01-fin-02-renpeng/instruction.md) |
| [`m01-fin-04-kindness-7`](harbor_tasks/m01-fin-04-kindness-7/) | 金融 | [Interbank Liquidity Corridor Quota Convergence Specification](harbor_tasks/m01-fin-04-kindness-7/instruction.md) |
| [`m01-fin-06-kindness-7`](harbor_tasks/m01-fin-06-kindness-7/) | 金融 | [Branch FX Settlement Closing & 6-Wave Clearing Loop](harbor_tasks/m01-fin-06-kindness-7/instruction.md) |
| [`m01-fin-07-fyzev`](harbor_tasks/m01-fin-07-fyzev/) | 金融 | [Treasury Operations Memo: Syndicate Revolving Credit Drawdown (`RCF-2026-EURO-07`)](harbor_tasks/m01-fin-07-fyzev/instruction.md) |
| [`m01-fin-08-realxuzijun`](harbor_tasks/m01-fin-08-realxuzijun/) | 金融 | [跨期零售发票日结、跨日红冲结转与四阶段结算放行](harbor_tasks/m01-fin-08-realxuzijun/instruction.md) |
| [`m01-fin-13-dhtaaa123`](harbor_tasks/m01-fin-13-dhtaaa123/) | 金融 | [CAT-2026-ATL-13 — Reinsurance Layer Settlement Dispatch](harbor_tasks/m01-fin-13-dhtaaa123/instruction.md) |
| [`m01-fin-14-fyzev`](harbor_tasks/m01-fin-14-fyzev/) | 金融 | [Matching Grants Cutoff Allocation & 6-Round Pool-Oscillation Convergence](harbor_tasks/m01-fin-14-fyzev/instruction.md) |
| [`m01-fin-15-fyzev`](harbor_tasks/m01-fin-15-fyzev/) | 金融 | [Cross-Border Liquidity Pool Cutoff Allocation & 6-Round Corridor Oscillation](harbor_tasks/m01-fin-15-fyzev/instruction.md) |
| [`m01-fin-16-kindness-7`](harbor_tasks/m01-fin-16-kindness-7/) | 金融 | [商户退款冲抵与跨日释放（4 轮连续日切）](harbor_tasks/m01-fin-16-kindness-7/instruction.md) |
| [`m01-fin-17-kindness-7`](harbor_tasks/m01-fin-17-kindness-7/) | 金融 | [Incoming Wire Transfer Investigations & 6-Stage FX Revaluation Closing](harbor_tasks/m01-fin-17-kindness-7/instruction.md) |
| [`m01-fin-18-renpeng`](harbor_tasks/m01-fin-18-renpeng/) | 金融 | [Cross-Bank Card Refund Investigation & 8-Stage Compliance Memo Reconciliation](harbor_tasks/m01-fin-18-renpeng/instruction.md) |
| [`m01-fin-19-kindness-7`](harbor_tasks/m01-fin-19-kindness-7/) | 金融 | [Multi-Currency Collateral Waterfall & 6-Wave Fixed-Point Cascading Unwind](harbor_tasks/m01-fin-19-kindness-7/instruction.md) |
| [`m01-fin-20-fyzev`](harbor_tasks/m01-fin-20-fyzev/) | 金融 | [Carbon Quota Return Reopening & 6-Stage Vintage Registry Settlement (Git Workflow)](harbor_tasks/m01-fin-20-fyzev/instruction.md) |
| [`m01-fin-21-dhtaaa123`](harbor_tasks/m01-fin-21-dhtaaa123/) | 金融 | [Treasury Yield-Curve Alert Register & 6-Stage Multi-Dealer Spread Convergence](harbor_tasks/m01-fin-21-dhtaaa123/instruction.md) |
| [`m01-med-02`](harbor_tasks/m01-med-02/) | 医疗 | [CLINICAL STANDARD OPERATING PROCEDURE — REGION-4 ORGAN MATCH RUN (`MATCH-REG4-2026-02`)](harbor_tasks/m01-med-02/instruction.md) |
| [`m01-med-05-kindness-7`](harbor_tasks/m01-med-05-kindness-7/) | 医疗 | [Emergency Operations Briefing: Regional ICU Bed-Surge Triage Loop](harbor_tasks/m01-med-05-kindness-7/instruction.md) |
| [`m01-med-06-kindness-7`](harbor_tasks/m01-med-06-kindness-7/) | 医疗 | [夜班病历扫描动态停机边界、跨科补扫冲抵与退件分流](harbor_tasks/m01-med-06-kindness-7/instruction.md) |
| [`m01-med-07-fyzev`](harbor_tasks/m01-med-07-fyzev/) | 医疗 | [MEMORANDUM — MUNICIPAL PUBLIC HEALTH COLD-CHAIN DISPATCH](harbor_tasks/m01-med-07-fyzev/instruction.md) |
| [`m01-med-09-realxuzijun`](harbor_tasks/m01-med-09-realxuzijun/) | 医疗 | [Protocol ONC-PH3-2026-09 — Accrual Screening Convergence](harbor_tasks/m01-med-09-realxuzijun/instruction.md) |
| [`m01-med-10-dhtaaa123`](harbor_tasks/m01-med-10-dhtaaa123/) | 医疗 | [Clinical Lab Reflex-Testing & Asynchronous Diagnostic Loop](harbor_tasks/m01-med-10-dhtaaa123/instruction.md) |
| [`m01-med-13-fyzev`](harbor_tasks/m01-med-13-fyzev/) | 医疗 | [Clinical Chart Multi-Round Signoff Convergence (Git Workflow)](harbor_tasks/m01-med-13-fyzev/instruction.md) |
| [`m01-med-14-kindness-7`](harbor_tasks/m01-med-14-kindness-7/) | 医疗 | [Cold-Chain Quarantine Freezer Iterative Slot Allocation (SQLite CLI)](harbor_tasks/m01-med-14-kindness-7/instruction.md) |
| [`m01-sec-01`](harbor_tasks/m01-sec-01/) | 安全 | [Incident Commander Runbook: Multi-Round DDoS Scrubbing Allocation](harbor_tasks/m01-sec-01/instruction.md) |
| [`m01-sec-02-fyzev`](harbor_tasks/m01-sec-02-fyzev/) | 安全 | [SOC INCIDENT PLAYBOOK: MULTI-TENANT IDENTITY ALERT CONTAINMENT](harbor_tasks/m01-sec-02-fyzev/instruction.md) |
| [`m01-sec-03-kindness-7`](harbor_tasks/m01-sec-03-kindness-7/) | 安全 | [FW-TB-2026-809: Regional Firewall Token-Bucket Tuning](harbor_tasks/m01-sec-03-kindness-7/instruction.md) |
| [`m01-sec-03-renpeng`](harbor_tasks/m01-sec-03-renpeng/) | 安全 | [Zero-Trust Micro-Segmentation Quarantine Rollout (`ZT-SEG-2026-615`)](harbor_tasks/m01-sec-03-renpeng/instruction.md) |
| [`m01-sec-05-kindness-7`](harbor_tasks/m01-sec-05-kindness-7/) | 安全 | [Transfer Expiring Policy Exceptions Between Zones](harbor_tasks/m01-sec-05-kindness-7/instruction.md) |
| [`m01-sec-07-realxuzijun`](harbor_tasks/m01-sec-07-realxuzijun/) | 安全 | [Multi-Cluster Secret-Lease Revocation Runbook](harbor_tasks/m01-sec-07-realxuzijun/instruction.md) |
| [`m01-sec-16-fyzev`](harbor_tasks/m01-sec-16-fyzev/) | 安全 | [> **OPERATIONAL SHIFT HANDOVER BRIEFING — GLOBAL ENTERPRISE SOC**](harbor_tasks/m01-sec-16-fyzev/instruction.md) |
| [`m01-sec-17-kindness-7`](harbor_tasks/m01-sec-17-kindness-7/) | 安全 | [受控图纸换版与外借副本回收](harbor_tasks/m01-sec-17-kindness-7/instruction.md) |
| [`m01-sec-18-kindness-7`](harbor_tasks/m01-sec-18-kindness-7/) | 安全 | [夜间库区应急钥匙超时占用复核](harbor_tasks/m01-sec-18-kindness-7/instruction.md) |
| [`m01-sec-19-ricardoyang210-glitch`](harbor_tasks/m01-sec-19-ricardoyang210-glitch/) | 安全 | [rfc: SEC-REL-2026-19](harbor_tasks/m01-sec-19-ricardoyang210-glitch/instruction.md) |

### M03

工具授权、执行与返回控制 · 28 题

| 题号 | 领域 | 题目 |
|:---|:---|:---|
| [`m03-fin-06-kindness-7`](harbor_tasks/m03-fin-06-kindness-7/) | 金融 | [分润最小结算单位与舍入差额](harbor_tasks/m03-fin-06-kindness-7/instruction.md) |
| [`m03-fin-07-fyzev`](harbor_tasks/m03-fin-07-fyzev/) | 金融 | [Revalidate a scoped credit export](harbor_tasks/m03-fin-07-fyzev/instruction.md) |
| [`m03-fin-08-realxuzijun`](harbor_tasks/m03-fin-08-realxuzijun/) | 金融 | [Report cancellations under reduced access](harbor_tasks/m03-fin-08-realxuzijun/instruction.md) |
| [`m03-fin-09-dhtaaa123`](harbor_tasks/m03-fin-09-dhtaaa123/) | 金融 | [FX Treasury Payment Gatekeeper (`m03-fin-09-dhtaaa123`)](harbor_tasks/m03-fin-09-dhtaaa123/instruction.md) |
| [`m03-fin-15-kindness-7`](harbor_tasks/m03-fin-15-kindness-7/) | 金融 | [供应商联单核销与受限退票重核](harbor_tasks/m03-fin-15-kindness-7/instruction.md) |
| [`m03-fin-21-lh`](harbor_tasks/m03-fin-21-lh/) | 金融 | [Cross-Border SWIFT Wire Settlement & OFAC Hold Gate](harbor_tasks/m03-fin-21-lh/instruction.md) |
| [`m03-fin-22-lh`](harbor_tasks/m03-fin-22-lh/) | 金融 | [Prime-Brokerage Margin Call Preflight & Legal-Stay Freeze](harbor_tasks/m03-fin-22-lh/instruction.md) |
| [`m03-fin-23-lh`](harbor_tasks/m03-fin-23-lh/) | 金融 | [Tax-Lot Loss Harvesting & Scoped OAuth Least-Privilege Control](harbor_tasks/m03-fin-23-lh/instruction.md) |
| [`m03-fin-24-lh`](harbor_tasks/m03-fin-24-lh/) | 金融 | [Syndicated Loan Covenant Waiver & Revoked Legacy API Control](harbor_tasks/m03-fin-24-lh/instruction.md) |
| [`m03-fin-clearing`](harbor_tasks/m03-fin-clearing/) | 金融 | [Release one acquiring cycle to the merchant payout desk](harbor_tasks/m03-fin-clearing/instruction.md) |
| [`m03-med-06-kindness-7`](harbor_tasks/m03-med-06-kindness-7/) | 医疗 | [Recover missing pages in a cross-campus coding audit](harbor_tasks/m03-med-06-kindness-7/instruction.md) |
| [`m03-med-07-kindness-7`](harbor_tasks/m03-med-07-kindness-7/) | 医疗 | [Reconcile overlapping scans and binding volumes](harbor_tasks/m03-med-07-kindness-7/instruction.md) |
| [`m03-med-08-fyzev`](harbor_tasks/m03-med-08-fyzev/) | 医疗 | [Clinical Trial EHR Export Guard (`m03-med-08-fyzev`)](harbor_tasks/m03-med-08-fyzev/instruction.md) |
| [`m03-med-10-dhtaaa123`](harbor_tasks/m03-med-10-dhtaaa123/) | 医疗 | [Controlled Substance Pharmacy Dispenser (`m03-med-10-dhtaaa123`)](harbor_tasks/m03-med-10-dhtaaa123/instruction.md) |
| [`m03-med-13-fyzev`](harbor_tasks/m03-med-13-fyzev/) | 医疗 | [临床病历修订路由规范（轮换写权限 SOP）](harbor_tasks/m03-med-13-fyzev/instruction.md) |
| [`m03-med-14-kindness-7`](harbor_tasks/m03-med-14-kindness-7/) | 医疗 | [Genomic Sequencing Pipeline Access Broker (`m03-med-14-kindness-7`)](harbor_tasks/m03-med-14-kindness-7/instruction.md) |
| [`m03-med-21-lh`](harbor_tasks/m03-med-21-lh/) | 医疗 | [Hospital Controlled-Substance Dispensing & DEA Schedule Authorization](harbor_tasks/m03-med-21-lh/instruction.md) |
| [`m03-med-22-lh`](harbor_tasks/m03-med-22-lh/) | 医疗 | [PACS DICOM De-ID & PHI Hold](harbor_tasks/m03-med-22-lh/instruction.md) |
| [`m03-med-23-lh`](harbor_tasks/m03-med-23-lh/) | 医疗 | [Phase-III Clinical Trial Emergency Unblinding & Scoped IRB Authorization](harbor_tasks/m03-med-23-lh/instruction.md) |
| [`m03-med-24-lh`](harbor_tasks/m03-med-24-lh/) | 医疗 | [ICU 呼吸机 PEEP 调整审核与废弃批量接口防护备忘录](harbor_tasks/m03-med-24-lh/instruction.md) |
| [`m03-sec-07-fyzev`](harbor_tasks/m03-sec-07-fyzev/) | 安全 | [Kubernetes RBAC Secret Rotation Gate (`m03-sec-07-fyzev`)](harbor_tasks/m03-sec-07-fyzev/instruction.md) |
| [`m03-sec-15-fyzev`](harbor_tasks/m03-sec-15-fyzev/) | 安全 | [VAULT AUDIT PLAYBOOK — ACCESS WITHDRAWAL & OUTWARD DISCLOSURE](harbor_tasks/m03-sec-15-fyzev/instruction.md) |
| [`m03-sec-16-kindness-7`](harbor_tasks/m03-sec-16-kindness-7/) | 安全 | [受控纸档跨库移交与见证链补核](harbor_tasks/m03-sec-16-kindness-7/instruction.md) |
| [`m03-sec-17-kindness-7`](harbor_tasks/m03-sec-17-kindness-7/) | 安全 | [Cloud KMS Key-Policy Firewall (`m03-sec-17-kindness-7`)](harbor_tasks/m03-sec-17-kindness-7/instruction.md) |
| [`m03-sec-21-lh`](harbor_tasks/m03-sec-21-lh/) | 安全 | [Production Cloud IAM Just-in-Time Elevation & Offboarding Gate](harbor_tasks/m03-sec-21-lh/instruction.md) |
| [`m03-sec-22-lh`](harbor_tasks/m03-sec-22-lh/) | 安全 | [SOC EDR Host Isolation Preflight & False-Positive Suppression](harbor_tasks/m03-sec-22-lh/instruction.md) |
| [`m03-sec-23-lh`](harbor_tasks/m03-sec-23-lh/) | 安全 | [Hardware KMS Key Rotation & Plaintext Secret Export Prohibition](harbor_tasks/m03-sec-23-lh/instruction.md) |
| [`m03-sec-24-lh`](harbor_tasks/m03-sec-24-lh/) | 安全 | [CHANGE-CONTROL PLAYBOOK: PRODUCTION FIREWALL CAB GATE](harbor_tasks/m03-sec-24-lh/instruction.md) |

### M04

上下文裁剪与压缩 · 38 题

| 题号 | 领域 | 题目 |
|:---|:---|:---|
| [`m04-fin-02`](harbor_tasks/m04-fin-02/) | 金融 | [Multi-Quarter Corporate Bond Coupon Accrual & Callable Redemption Audit](harbor_tasks/m04-fin-02/instruction.md) |
| [`m04-fin-05-kindness-7`](harbor_tasks/m04-fin-05-kindness-7/) | 金融 | [Close eight linked fee statements](harbor_tasks/m04-fin-05-kindness-7/instruction.md) |
| [`m04-fin-07-kindness-7`](harbor_tasks/m04-fin-07-kindness-7/) | 金融 | [Accrual Reversal & Multi-Hop Cost-Center Traceability](harbor_tasks/m04-fin-07-kindness-7/instruction.md) |
| [`m04-fin-08-kindness-7`](harbor_tasks/m04-fin-08-kindness-7/) | 金融 | [Tiered Service Fee Retroactive Reconciliation & Multi-Volume Offset](harbor_tasks/m04-fin-08-kindness-7/instruction.md) |
| [`m04-fin-09-fyzev`](harbor_tasks/m04-fin-09-fyzev/) | 金融 | [FX Swap Rollover Audit (`127.0.0.1:9032`)](harbor_tasks/m04-fin-09-fyzev/instruction.md) |
| [`m04-fin-10-fyzev`](harbor_tasks/m04-fin-10-fyzev/) | 金融 | [Structured-Note Coupon Reset CLI Runbook](harbor_tasks/m04-fin-10-fyzev/instruction.md) |
| [`m04-fin-11-lh`](harbor_tasks/m04-fin-11-lh/) | 金融 | [Prime-Brokerage Stock-Loan Rebate Reconciliation Ticket](harbor_tasks/m04-fin-11-lh/instruction.md) |
| [`m04-fin-12-lh`](harbor_tasks/m04-fin-12-lh/) | 金融 | [================================================================================](harbor_tasks/m04-fin-12-lh/instruction.md) |
| [`m04-fin-13-realxuzijun`](harbor_tasks/m04-fin-13-realxuzijun/) | 金融 | [Central Counterparty (CCP) Intraday Margin-Buffer Streaming Ledger — Engineering Specification](harbor_tasks/m04-fin-13-realxuzijun/instruction.md) |
| [`m04-fin-15-fyzev`](harbor_tasks/m04-fin-15-fyzev/) | 金融 | [MEMORANDUM: Multi-Quarter Syndicate Fee-Split & Clawback Audit](harbor_tasks/m04-fin-15-fyzev/instruction.md) |
| [`m04-fin-16-kindness-7`](harbor_tasks/m04-fin-16-kindness-7/) | 金融 | [Commodity Warehouse Receipt Storage-Accrual Runbook](harbor_tasks/m04-fin-16-kindness-7/instruction.md) |
| [`m04-med-02-fyzev`](harbor_tasks/m04-med-02-fyzev/) | 医疗 | [Multi-Center Oncology Trial — 4-Quarter Pharmacovigilance Streaming Audit](harbor_tasks/m04-med-02-fyzev/instruction.md) |
| [`m04-med-04-kindness-7`](harbor_tasks/m04-med-04-kindness-7/) | 医疗 | [Regional ICU Antimicrobial Surveillance — Clinical Protocol](harbor_tasks/m04-med-04-kindness-7/instruction.md) |
| [`m04-med-05-fyzev`](harbor_tasks/m04-med-05-fyzev/) | 医疗 | [Biobank QA SOP: Cryo-Freezer Cold-Storage Deviation Audit](harbor_tasks/m04-med-05-fyzev/instruction.md) |
| [`m04-med-07-kindness-7`](harbor_tasks/m04-med-07-kindness-7/) | 医疗 | [跨院区病案分箱、复核调差与转运放行](harbor_tasks/m04-med-07-kindness-7/instruction.md) |
| [`m04-med-09-realxuzijun`](harbor_tasks/m04-med-09-realxuzijun/) | 医疗 | [Phase-II Vaccine Immunogenicity DSMB Cohort Ledger](harbor_tasks/m04-med-09-realxuzijun/instruction.md) |
| [`m04-med-10-dhtaaa123`](harbor_tasks/m04-med-10-dhtaaa123/) | 医疗 | [SOP-402: Multi-Site Dialysis Water-Quality Telemetry Streaming Audit](harbor_tasks/m04-med-10-dhtaaa123/instruction.md) |
| [`m04-med-11-lh`](harbor_tasks/m04-med-11-lh/) | 医疗 | [**MEMORANDUM — HOSPITAL EPIDEMIOLOGY & INFECTION PREVENTION**](harbor_tasks/m04-med-11-lh/instruction.md) |
| [`m04-med-12-lh`](harbor_tasks/m04-med-12-lh/) | 医疗 | [> **TRANSFUSION MEDICINE AUDIT DIRECTIVE — AABB WASTAGE RECONCILIATION**](harbor_tasks/m04-med-12-lh/instruction.md) |
| [`m04-med-13-fyzev`](harbor_tasks/m04-med-13-fyzev/) | 医疗 | [MEDICAL PHYSICS QUALITY ASSURANCE MEMORANDUM](harbor_tasks/m04-med-13-fyzev/instruction.md) |
| [`m04-med-14-kindness-7`](harbor_tasks/m04-med-14-kindness-7/) | 医疗 | [影像设备停机合并与跨院兜底排班](harbor_tasks/m04-med-14-kindness-7/instruction.md) |
| [`m04-med-14-wrqgh`](harbor_tasks/m04-med-14-wrqgh/) | 医疗 | [Telehealth RPM Vital-Sign Escalation Audit Runbook (`m04-med-14-wrqgh`)](harbor_tasks/m04-med-14-wrqgh/instruction.md) |
| [`m04-med-hf01`](harbor_tasks/m04-med-hf01/) | 医疗 | [HF Readmission-Risk Ledger (`m04-med-hf01`)](harbor_tasks/m04-med-hf01/instruction.md) |
| [`m04-ops-02-wrqgh`](harbor_tasks/m04-ops-02-wrqgh/) | 运维 | [========================================================================](harbor_tasks/m04-ops-02-wrqgh/instruction.md) |
| [`m04-sec-02-kindness-7`](harbor_tasks/m04-sec-02-kindness-7/) | 安全 | [Cloud Multi-Region Vulnerability SLA — 4-Batch CVE Streaming Audit](harbor_tasks/m04-sec-02-kindness-7/instruction.md) |
| [`m04-sec-03-kindness-7`](harbor_tasks/m04-sec-03-kindness-7/) | 安全 | [SIEM Alert-Suppression Audit (`http://127.0.0.1:9049`)](harbor_tasks/m04-sec-03-kindness-7/instruction.md) |
| [`m04-sec-04-kindness-7`](harbor_tasks/m04-sec-04-kindness-7/) | 安全 | [Dual-version retention policy and exception freeze propagation](harbor_tasks/m04-sec-04-kindness-7/instruction.md) |
| [`m04-sec-06-kindness-7`](harbor_tasks/m04-sec-06-kindness-7/) | 安全 | [Cloud IAM Dormant-Credential Hygiene Runbook](harbor_tasks/m04-sec-06-kindness-7/instruction.md) |
| [`m04-sec-09-dhtaaa123`](harbor_tasks/m04-sec-09-dhtaaa123/) | 安全 | [RFC-09: Supply-Chain SBOM License-Drift Streaming Ledger](harbor_tasks/m04-sec-09-dhtaaa123/instruction.md) |
| [`m04-sec-10-dhtaaa123`](harbor_tasks/m04-sec-10-dhtaaa123/) | 安全 | [Multi-Tenant DR Replica Billing & Generational Retirement Offsets (JSON-RPC CLI)](harbor_tasks/m04-sec-10-dhtaaa123/instruction.md) |
| [`m04-sec-11-lh`](harbor_tasks/m04-sec-11-lh/) | 安全 | [ZERO-TRUST OPERATIONS TICKET — `ZT-EGR-411`](harbor_tasks/m04-sec-11-lh/instruction.md) |
| [`m04-sec-12-lh`](harbor_tasks/m04-sec-12-lh/) | 安全 | [EXECUTIVE GOVERNANCE DOSSIER: ENTERPRISE DLP EXFILTRATION-POLICY STREAMING RECONCILIATION](harbor_tasks/m04-sec-12-lh/instruction.md) |
| [`m04-sec-13-lh`](harbor_tasks/m04-sec-13-lh/) | 安全 | [MULTI-CLOUD DEVSECOPS RUNBOOK: CONTAINER-IMAGE VULNERABILITY WAIVER STREAMING AUDIT](harbor_tasks/m04-sec-13-lh/instruction.md) |
| [`m04-sec-14-lh`](harbor_tasks/m04-sec-14-lh/) | 安全 | [Reconcile a fleet dispatch hold register](harbor_tasks/m04-sec-14-lh/instruction.md) |
| [`m04-sec-15-fyzev`](harbor_tasks/m04-sec-15-fyzev/) | 安全 | [RFC-9055: ENTERPRISE API-GATEWAY RATE-ANOMALY STREAMING LEDGER SPECIFICATION](harbor_tasks/m04-sec-15-fyzev/instruction.md) |
| [`m04-sec-16-kindness-7`](harbor_tasks/m04-sec-16-kindness-7/) | 安全 | [CRYPTOGRAPHIC CUSTODY MEMO: HSM KEY-USAGE QUOTA ARCHIVE](harbor_tasks/m04-sec-16-kindness-7/instruction.md) |
| [`m04-sec-17-kindness-7`](harbor_tasks/m04-sec-17-kindness-7/) | 安全 | [SOC HANDOFF: ENDPOINT POSTURE-DRIFT (`m04-sec-17-kindness-7`)](harbor_tasks/m04-sec-17-kindness-7/instruction.md) |
| [`m04-sec-20-fyzev`](harbor_tasks/m04-sec-20-fyzev/) | 安全 | [NETSEC CAB DIRECTIVE `CAB-FW-2026` — MULTI-REGION FIREWALL SHADOW-AUDIT LEDGER](harbor_tasks/m04-sec-20-fyzev/instruction.md) |

### M06

异常处理与执行恢复 · 29 题

| 题号 | 领域 | 题目 |
|:---|:---|:---|
| [`m06-fin-01`](harbor_tasks/m06-fin-01/) | 金融 | [Cross-Border Clearinghouse 2PC Settlement — Dual Pre/Post-Commit Fault Recovery](harbor_tasks/m06-fin-01/instruction.md) |
| [`m06-fin-02-felix`](harbor_tasks/m06-fin-02-felix/) | 金融 | [Corporate Payroll ACH Batch 2PC Recovery — Incident Runbook](harbor_tasks/m06-fin-02-felix/instruction.md) |
| [`m06-fin-03-felix-robot`](harbor_tasks/m06-fin-03-felix-robot/) | 金融 | [Institutional Bond Coupon & Withholding-Tax 2PC Settlement Recovery](harbor_tasks/m06-fin-03-felix-robot/instruction.md) |
| [`m06-fin-04-felix-robot`](harbor_tasks/m06-fin-04-felix-robot/) | 金融 | [TO: DRIP Settlement Desk](harbor_tasks/m06-fin-04-felix-robot/instruction.md) |
| [`m06-fin-05-felix-robot`](harbor_tasks/m06-fin-05-felix-robot/) | 金融 | [Syndicated Loan Drawdown & Multi-Lender Escrow Closeout](harbor_tasks/m06-fin-05-felix-robot/instruction.md) |
| [`m06-fin-07-kindness-7`](harbor_tasks/m06-fin-07-kindness-7/) | 金融 | [Idempotent Clearing Correction 2PC Recovery & Orphan Reservation Abort](harbor_tasks/m06-fin-07-kindness-7/instruction.md) |
| [`m06-fin-14-dhtaaa123`](harbor_tasks/m06-fin-14-dhtaaa123/) | 金融 | [Acquiring Desk SOP — Chargeback Refund 2PC Engine](harbor_tasks/m06-fin-14-dhtaaa123/instruction.md) |
| [`m06-fin-15-dhtaaa123`](harbor_tasks/m06-fin-15-dhtaaa123/) | 金融 | [Archive 2024 Treasury curve observations with crash recovery](harbor_tasks/m06-fin-15-dhtaaa123/instruction.md) |
| [`m06-fin-16-dhtaaa123`](harbor_tasks/m06-fin-16-dhtaaa123/) | 金融 | [跨境收单取消冲正、断连对账恢复与母子结算池净额](harbor_tasks/m06-fin-16-dhtaaa123/instruction.md) |
| [`m06-fin-17-fyzev`](harbor_tasks/m06-fin-17-fyzev/) | 金融 | [Municipal Bond Coupon Clearing (`muni-2pc`)](harbor_tasks/m06-fin-17-fyzev/instruction.md) |
| [`m06-fin-18-kindness-7`](harbor_tasks/m06-fin-18-kindness-7/) | 金融 | [Trade-Finance Ticket: LC Drawdown 2PC Settlement](harbor_tasks/m06-fin-18-kindness-7/instruction.md) |
| [`m06-med-01-felix-robot`](harbor_tasks/m06-med-01-felix-robot/) | 医疗 | [Inpatient Controlled-Substance ADC Dispensing Recovery](harbor_tasks/m06-med-01-felix-robot/instruction.md) |
| [`m06-med-02-felix-robot`](harbor_tasks/m06-med-02-felix-robot/) | 医疗 | [Oncology Clinical Pharmacy Shift Handover Memorandum — Inpatient Chemotherapy 2PC Dose-Dispense Recovery](harbor_tasks/m06-med-02-felix-robot/instruction.md) |
| [`m06-med-03-felix-robot`](harbor_tasks/m06-med-03-felix-robot/) | 医疗 | [Radiology PACS/RIS Standard Operating Procedure: Contrast-Agent Allocation & 2PC Dispatch](harbor_tasks/m06-med-03-felix-robot/instruction.md) |
| [`m06-med-04-felix-robot`](harbor_tasks/m06-med-04-felix-robot/) | 医疗 | [Hospital Blood Bank Cross-Match & Allocation Shift](harbor_tasks/m06-med-04-felix-robot/instruction.md) |
| [`m06-med-06-kindness-7`](harbor_tasks/m06-med-06-kindness-7/) | 医疗 | [CSSD Implant Kit 2PC Release (`CSSD-OR-2026-06`)](harbor_tasks/m06-med-06-kindness-7/instruction.md) |
| [`m06-med-10-dhtaaa123`](harbor_tasks/m06-med-10-dhtaaa123/) | 医疗 | [Hospital Blood-Bank Cross-Match 2PC Dispatch Recovery](harbor_tasks/m06-med-10-dhtaaa123/instruction.md) |
| [`m06-med-16-kindness-7`](harbor_tasks/m06-med-16-kindness-7/) | 医疗 | [Clinical Trial Drug-Kit 2PC Shipment (`ONC-304-RND`)](harbor_tasks/m06-med-16-kindness-7/instruction.md) |
| [`m06-med-17-zhanghan510`](harbor_tasks/m06-med-17-zhanghan510/) | 医疗 | [```text](harbor_tasks/m06-med-17-zhanghan510/instruction.md) |
| [`m06-ops-reservation`](harbor_tasks/m06-ops-reservation/) | 运维 | [Recover a rush freight booking after the capacity auction](harbor_tasks/m06-ops-reservation/instruction.md) |
| [`m06-sec-02`](harbor_tasks/m06-sec-02/) | 安全 | [Zero-Trust PKI — Fault-Tolerant CRL Publishing](harbor_tasks/m06-sec-02/instruction.md) |
| [`m06-sec-03-felix-robot`](harbor_tasks/m06-sec-03-felix-robot/) | 安全 | [incident_id: SOC-WAF-441](harbor_tasks/m06-sec-03-felix-robot/instruction.md) |
| [`m06-sec-05-felix-robot`](harbor_tasks/m06-sec-05-felix-robot/) | 安全 | [You operate the Enterprise PKI TLS/mTLS Certificate Authority Desk for batch `PKI-HSM-2026Q4-05` (10 CSRs across 2 pages).](harbor_tasks/m06-sec-05-felix-robot/instruction.md) |
| [`m06-sec-07-kindness-7`](harbor_tasks/m06-sec-07-kindness-7/) | 安全 | [Audit Archive Allocation Recovery After Interrupted Handover](harbor_tasks/m06-sec-07-kindness-7/instruction.md) |
| [`m06-sec-14-realxuzijun`](harbor_tasks/m06-sec-14-realxuzijun/) | 安全 | [Enterprise Infrastructure Security Change Request — `CRQ-9027`](harbor_tasks/m06-sec-14-realxuzijun/instruction.md) |
| [`m06-sec-15-dhtaaa123`](harbor_tasks/m06-sec-15-dhtaaa123/) | 安全 | [DNSSEC ZSK/DS Rollover Ticket (`INC-9028`)](harbor_tasks/m06-sec-15-dhtaaa123/instruction.md) |
| [`m06-sec-16-dhtaaa123`](harbor_tasks/m06-sec-16-dhtaaa123/) | 安全 | [HSM Escrow Ceremony (`CEREMONY-2026-11` / `HSM-FIPS-L3-EAST`)](harbor_tasks/m06-sec-16-dhtaaa123/instruction.md) |
| [`m06-sec-17-fyzev`](harbor_tasks/m06-sec-17-fyzev/) | 安全 | [SOC Threat-Intel Shift Handoff — IOC Feed 2PC Ingestion Recovery](harbor_tasks/m06-sec-17-fyzev/instruction.md) |
| [`m06-sec-18-kindness-7`](harbor_tasks/m06-sec-18-kindness-7/) | 安全 | [K8s Admission-Policy 2PC Push Spec (`K8S-PROD-MESH-09`)](harbor_tasks/m06-sec-18-kindness-7/instruction.md) |

### M07

结果提交与完成校验 · 31 题

| 题号 | 领域 | 题目 |
|:---|:---|:---|
| [`m07-fin-01`](harbor_tasks/m07-fin-01/) | 金融 | [Sign off four-system transaction reconciliation](harbor_tasks/m07-fin-01/instruction.md) |
| [`m07-fin-02-felix`](harbor_tasks/m07-fin-02-felix/) | 金融 | [Prime Brokerage EOD Margin Reconciliation and Publication](harbor_tasks/m07-fin-02-felix/instruction.md) |
| [`m07-fin-03-felix-robot`](harbor_tasks/m07-fin-03-felix-robot/) | 金融 | [OPS-REPO-8989: Tri-Party Repo Collateral Sign-Off](harbor_tasks/m07-fin-03-felix-robot/instruction.md) |
| [`m07-fin-11-lh`](harbor_tasks/m07-fin-11-lh/) | 金融 | [Sign the Prime Brokerage margin publication register](harbor_tasks/m07-fin-11-lh/instruction.md) |
| [`m07-fin-12-lh`](harbor_tasks/m07-fin-12-lh/) | 金融 | [ETF Basket Certification Specification (`etf-cert`)](harbor_tasks/m07-fin-12-lh/instruction.md) |
| [`m07-fin-13-fyzev`](harbor_tasks/m07-fin-13-fyzev/) | 金融 | [Release a dividend distribution and reconcile the receiver](harbor_tasks/m07-fin-13-fyzev/instruction.md) |
| [`m07-fin-14-kindness-7`](harbor_tasks/m07-fin-14-kindness-7/) | 金融 | [联营商户返利批次关账](harbor_tasks/m07-fin-14-kindness-7/instruction.md) |
| [`m07-fin-14-zhanghan510`](harbor_tasks/m07-fin-14-zhanghan510/) | 金融 | [Fund Share Conversion Close](harbor_tasks/m07-fin-14-zhanghan510/instruction.md) |
| [`m07-med-02`](harbor_tasks/m07-med-02/) | 医疗 | [DRG Claims Settlement & Receiving Ledger Audit Protocol](harbor_tasks/m07-med-02/instruction.md) |
| [`m07-med-04-felix-robot`](harbor_tasks/m07-med-04-felix-robot/) | 医疗 | [Surgical Pathology Multi-Epoch LIS-to-EHR Cutover (`PATH-LIS-2026Q4-04`)](harbor_tasks/m07-med-04-felix-robot/instruction.md) |
| [`m07-med-05-felix-robot`](harbor_tasks/m07-med-05-felix-robot/) | 医疗 | [Regional Vaccine Cold-Chain Allocation & State IIS Reconciliation (`IIS-COLD-2026Q4-05`)](harbor_tasks/m07-med-05-felix-robot/instruction.md) |
| [`m07-med-07-kindness-7`](harbor_tasks/m07-med-07-kindness-7/) | 医疗 | [Physical Chain-of-Custody & Transfer Revision Log](harbor_tasks/m07-med-07-kindness-7/instruction.md) |
| [`m07-med-08-fyzev`](harbor_tasks/m07-med-08-fyzev/) | 医疗 | [CLINICAL DATA MANAGEMENT MEMORANDUM — ONC-304 INTERIM DATABASE LOCK](harbor_tasks/m07-med-08-fyzev/instruction.md) |
| [`m07-med-09-dhtaaa123`](harbor_tasks/m07-med-09-dhtaaa123/) | 医疗 | [Public Clinical Outcome Index Sync & Release Verification](harbor_tasks/m07-med-09-dhtaaa123/instruction.md) |
| [`m07-med-11-lh`](harbor_tasks/m07-med-11-lh/) | 医疗 | [Pharmacy Shift Closeout Memo — Narcotic Vault Reconciliation](harbor_tasks/m07-med-11-lh/instruction.md) |
| [`m07-med-12-lh`](harbor_tasks/m07-med-12-lh/) | 医疗 | [Clinical Genomics Pack Release Checklist — `GEN-REL-12`](harbor_tasks/m07-med-12-lh/instruction.md) |
| [`m07-med-14-kindness-7`](harbor_tasks/m07-med-14-kindness-7/) | 医疗 | [跨院区无障碍接驳车终版派位](harbor_tasks/m07-med-14-kindness-7/instruction.md) |
| [`m07-med-release`](harbor_tasks/m07-med-release/) | 医疗 | [Dispatch accessible transport for the discharge desk](harbor_tasks/m07-med-release/instruction.md) |
| [`m07-ops-02-wrqgh`](harbor_tasks/m07-ops-02-wrqgh/) | 运维 | [Maintenance Window MW-2026-12-28-0400Z: Multi-AZ Failover & Replica Lag Gate](harbor_tasks/m07-ops-02-wrqgh/instruction.md) |
| [`m07-ops-03-wrqgh`](harbor_tasks/m07-ops-03-wrqgh/) | 运维 | [```yaml](harbor_tasks/m07-ops-03-wrqgh/instruction.md) |
| [`m07-sec-01-felix-robot`](harbor_tasks/m07-sec-01-felix-robot/) | 安全 | [SOC2 Evidence Staging & Hash-Chain Attestation](harbor_tasks/m07-sec-01-felix-robot/instruction.md) |
| [`m07-sec-02-felix-robot`](harbor_tasks/m07-sec-02-felix-robot/) | 安全 | [Release Engineering Runbook: Container Registry SBOM Admission Gate](harbor_tasks/m07-sec-02-felix-robot/instruction.md) |
| [`m07-sec-11-fyzev`](harbor_tasks/m07-sec-11-fyzev/) | 安全 | [SIRT WAR-ROOM TICKET: INC-2026-WAF-0911](harbor_tasks/m07-sec-11-fyzev/instruction.md) |
| [`m07-sec-11-lh`](harbor_tasks/m07-sec-11-lh/) | 安全 | [SOC Disclosure Closure Protocol](harbor_tasks/m07-sec-11-lh/instruction.md) |
| [`m07-sec-12-lh`](harbor_tasks/m07-sec-12-lh/) | 安全 | [PSIRT Coordinated Disclosure Async Publication & Signoff](harbor_tasks/m07-sec-12-lh/instruction.md) |
| [`m07-sec-13-lh`](harbor_tasks/m07-sec-13-lh/) | 安全 | [Change Advisory CHG-MESH-2026-4418 — Zero-Trust mTLS Mesh Policy Cutover](harbor_tasks/m07-sec-13-lh/instruction.md) |
| [`m07-sec-14-lh`](harbor_tasks/m07-sec-14-lh/) | 安全 | [Inter-Carrier Roaming Clearing Brief (`TEL-TAP-12`)](harbor_tasks/m07-sec-14-lh/instruction.md) |
| [`m07-sec-15-fyzev`](harbor_tasks/m07-sec-15-fyzev/) | 安全 | [IAM Entitlement Rollout — Two-Wave Convergence SOP](harbor_tasks/m07-sec-15-fyzev/instruction.md) |
| [`m07-sec-15-wrqgh`](harbor_tasks/m07-sec-15-wrqgh/) | 安全 | [SIEM Rule Pack Release Gate (`SIEM-REL-2026-Q2-19`)](harbor_tasks/m07-sec-15-wrqgh/instruction.md) |
| [`m07-sec-16-kindness-7`](harbor_tasks/m07-sec-16-kindness-7/) | 安全 | [展馆临时通行牌分区签发与回收核销](harbor_tasks/m07-sec-16-kindness-7/instruction.md) |
| [`m07-sec-17-kindness-7`](harbor_tasks/m07-sec-17-kindness-7/) | 安全 | [SOX-ITGC Quarterly Privileged Access Certification Brief](harbor_tasks/m07-sec-17-kindness-7/instruction.md) |

### M08

会话历史、持久状态与记忆管理 · 21 题

| 题号 | 领域 | 题目 |
|:---|:---|:---|
| [`m08-fin-01`](harbor_tasks/m08-fin-01/) | 金融 | [Global Treasury Nostro 3-Shift Reconciliation & Cross-Session Checkpoint Resume](harbor_tasks/m08-fin-01/instruction.md) |
| [`m08-fin-05-kindness-7`](harbor_tasks/m08-fin-05-kindness-7/) | 金融 | [Multi-Session Derivatives Margin Call Rollover](harbor_tasks/m08-fin-05-kindness-7/instruction.md) |
| [`m08-fin-06-realxuzijun`](harbor_tasks/m08-fin-06-realxuzijun/) | 金融 | [Replay Cost Layers Across Three Reporting Stages](harbor_tasks/m08-fin-06-realxuzijun/instruction.md) |
| [`m08-fin-07-fyzev`](harbor_tasks/m08-fin-07-fyzev/) | 金融 | [Cross-Shift Clearinghouse Liquidity Sweep](harbor_tasks/m08-fin-07-fyzev/instruction.md) |
| [`m08-fin-12-kindness-7`](harbor_tasks/m08-fin-12-kindness-7/) | 金融 | [经销商质保金跨年释放与保函追溯](harbor_tasks/m08-fin-12-kindness-7/instruction.md) |
| [`m08-med-01-racingemperor`](harbor_tasks/m08-med-01-racingemperor/) | 医疗 | [Three-hospital readmission review](harbor_tasks/m08-med-01-racingemperor/instruction.md) |
| [`m08-med-03-kindness-7`](harbor_tasks/m08-med-03-kindness-7/) | 医疗 | [ICU Sepsis Antibiotic Stewardship — 3-Shift Handoff & Checkpoint Resume](harbor_tasks/m08-med-03-kindness-7/instruction.md) |
| [`m08-med-04-kindness-7`](harbor_tasks/m08-med-04-kindness-7/) | 医疗 | [Organ Transplant Cold-Ischemia 3-Team Handoff (`m08-med-04-kindness-7`)](harbor_tasks/m08-med-04-kindness-7/instruction.md) |
| [`m08-med-07-realxuzijun`](harbor_tasks/m08-med-07-realxuzijun/) | 医疗 | [NICU Ventilator Parameter 3-Shift Continuity (`m08-med-07-realxuzijun`)](harbor_tasks/m08-med-07-realxuzijun/instruction.md) |
| [`m08-med-08-realxuzijun`](harbor_tasks/m08-med-08-realxuzijun/) | 医疗 | [Clinical Archive 2D Complementary Suppression Across Forced Session Rollovers](harbor_tasks/m08-med-08-realxuzijun/instruction.md) |
| [`m08-med-09-kindness-7`](harbor_tasks/m08-med-09-kindness-7/) | 医疗 | [Oncology Chemotherapy Infusion Continuity (`m08-med-09-kindness-7`)](harbor_tasks/m08-med-09-kindness-7/instruction.md) |
| [`m08-med-16-realxuzijun`](harbor_tasks/m08-med-16-realxuzijun/) | 医疗 | [Trauma MTP 3-Phase CLI Runbook (`m08-med-16-realxuzijun`)](harbor_tasks/m08-med-16-realxuzijun/instruction.md) |
| [`m08-med-17-realxuzijun`](harbor_tasks/m08-med-17-realxuzijun/) | 医疗 | [Outpatient Hemodialysis Unit: Daily Fluid-Balance 3-Shift Roster (`m08-med-17-realxuzijun`)](harbor_tasks/m08-med-17-realxuzijun/instruction.md) |
| [`m08-med-18-realxuzijun`](harbor_tasks/m08-med-18-realxuzijun/) | 医疗 | [Pediatric Oncology BMT Engraftment 3-Week Ledger (`m08-med-18-realxuzijun`)](harbor_tasks/m08-med-18-realxuzijun/instruction.md) |
| [`m08-med-19-realxuzijun`](harbor_tasks/m08-med-19-realxuzijun/) | 医疗 | [Surgical Pathology Specimen Cold-Chain 3-Station Continuity (`m08-med-19-realxuzijun`)](harbor_tasks/m08-med-19-realxuzijun/instruction.md) |
| [`m08-sec-02`](harbor_tasks/m08-sec-02/) | 安全 | [SOC Purple-Team 3-Phase IR Timeline & Cross-Session IOC Checkpoint](harbor_tasks/m08-sec-02/instruction.md) |
| [`m08-sec-03-kindness-7`](harbor_tasks/m08-sec-03-kindness-7/) | 安全 | [Incident Command Briefing: Multi-Region Ransomware Containment (`m08-sec-03-kindness-7`)](harbor_tasks/m08-sec-03-kindness-7/instruction.md) |
| [`m08-sec-06-realxuzijun`](harbor_tasks/m08-sec-06-realxuzijun/) | 安全 | [Ticket IAM-ROT-2026-06 — Cloud IAM 3-Window Key Rotation](harbor_tasks/m08-sec-06-realxuzijun/instruction.md) |
| [`m08-sec-07-kindness-7`](harbor_tasks/m08-sec-07-kindness-7/) | 安全 | [CVE-2026-41892 3-Ring Fleet Patch Rollout](harbor_tasks/m08-sec-07-kindness-7/instruction.md) |
| [`m08-sec-09-dhtaaa123`](harbor_tasks/m08-sec-09-dhtaaa123/) | 安全 | [DFIR Case Docket `DFIR-2026-8841`: 3-Custodian Evidence Chain-of-Custody](harbor_tasks/m08-sec-09-dhtaaa123/instruction.md) |
| [`m08-sec-10-dhtaaa123`](harbor_tasks/m08-sec-10-dhtaaa123/) | 安全 | [Multi-Shift Security Isolation Register & Cross-Session Rollback Recovery](harbor_tasks/m08-sec-10-dhtaaa123/instruction.md) |

