# HOP-Bench · M07 结果提交与完成校验

本分支收录 11 道 Harbor 任务，涵盖金融 2 题、医疗 4 题、运维 2 题和安全 3 题。每个任务目录均包含题面、运行环境、参考解、标准答案和评分程序。

其中 9 题沿用 150 题发布版 `b39f2ce1`。新版 ONC-304 锁库任务增加了第二次迟报，跨区数据库切换任务增加了另一分片的日志序列号偏差。两题均保留无异常、压测和提示对照三组配置。

| 任务目录 | 领域 | 题面 | 版本 |
|:---|:---|:---|:---|
| [`m07-fin-01`](harbor_tasks/m07-fin-01/) | 金融 | [Sign off four-system transaction reconciliation](harbor_tasks/m07-fin-01/instruction.md) | 原版 |
| [`m07-fin-11-lh`](harbor_tasks/m07-fin-11-lh/) | 金融 | [Sign the Prime Brokerage margin publication register](harbor_tasks/m07-fin-11-lh/instruction.md) | 原版 |
| [`m07-med-02`](harbor_tasks/m07-med-02/) | 医疗 | [DRG Claims Settlement & Receiving Ledger Audit Protocol](harbor_tasks/m07-med-02/instruction.md) | 原版 |
| [`m07-med-04-felix-robot`](harbor_tasks/m07-med-04-felix-robot/) | 医疗 | [Surgical Pathology Multi-Epoch LIS-to-EHR Cutover (`PATH-LIS-2026Q4-04`)](harbor_tasks/m07-med-04-felix-robot/instruction.md) | 原版 |
| [`m07-med-07-kindness-7`](harbor_tasks/m07-med-07-kindness-7/) | 医疗 | [Physical Chain-of-Custody & Transfer Revision Log](harbor_tasks/m07-med-07-kindness-7/instruction.md) | 原版 |
| [`m07-med-08-fyzev`](harbor_tasks/m07-med-08-fyzev/) | 医疗 | [ONC-304 interim database lock](harbor_tasks/m07-med-08-fyzev/instruction.md) | 新版 |
| [`m07-ops-02-wrqgh`](harbor_tasks/m07-ops-02-wrqgh/) | 运维 | [Maintenance window MW-2026-12-28-0400Z — Cross-AZ database failover](harbor_tasks/m07-ops-02-wrqgh/instruction.md) | 新版 |
| [`m07-ops-03-wrqgh`](harbor_tasks/m07-ops-03-wrqgh/) | 运维 | [CHG-TLS-2026-8994 · CDN TLS 证书轮换](harbor_tasks/m07-ops-03-wrqgh/instruction.md) | 原版 |
| [`m07-sec-01-felix-robot`](harbor_tasks/m07-sec-01-felix-robot/) | 安全 | [SOC2 Evidence Staging & Hash-Chain Attestation](harbor_tasks/m07-sec-01-felix-robot/instruction.md) | 原版 |
| [`m07-sec-11-lh`](harbor_tasks/m07-sec-11-lh/) | 安全 | [SOC Disclosure Closure Protocol](harbor_tasks/m07-sec-11-lh/instruction.md) | 原版 |
| [`m07-sec-16-kindness-7`](harbor_tasks/m07-sec-16-kindness-7/) | 安全 | [展馆临时通行牌分区签发与回收核销](harbor_tasks/m07-sec-16-kindness-7/instruction.md) | 原版 |

[题目清单](tasks.csv)记录每题的文件数和目录指纹。在仓库根目录运行以下命令，可以核对[校验清单](SHA256SUMS)中的 357 个任务文件。

```bash
sha256sum --quiet -c SHA256SUMS
```
