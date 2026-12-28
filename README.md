# HOP-Bench · zxy-eval

**89 道 Harbor 任务**，覆盖 6 个模块和 4 个业务领域。每道题都包含题面、运行环境、参考解、标准答案和评分程序。

[下载全部 89 题](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/releases/download/zxy-eval-40f26769/HOP-Bench-zxy-eval-40f26769.zip) · [总包校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/releases/download/zxy-eval-40f26769/HOP-Bench-zxy-eval-40f26769.zip.sha256) · [按题下载](#单题下载) · [题目清单 CSV](tasks.csv)

与[上一版 59 题](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/releases/tag/zxy-eval-634a904e)相比，本次新增 30 道、修订 18 道，另有 41 道内容未变。可在下方单题目录中查看每道题的变化。

## 题目分布

| 模块 | 金融 | 医疗 | 安全 | 运维 | 合计 |
|:---|---:|---:|---:|---:|---:|
| [M01](#m01) 执行循环与终止控制 | 4 | 4 | 4 | 0 | **12** |
| [M03](#m03) 工具授权、执行与返回控制 | 2 | 5 | 4 | 0 | **11** |
| [M04](#m04) 上下文裁剪与压缩 | 6 | 6 | 8 | 0 | **20** |
| [M06](#m06) 异常处理与执行恢复 | 5 | 3 | 4 | 0 | **12** |
| [M07](#m07) 结果提交与完成校验 | 4 | 4 | 9 | 2 | **19** |
| [M08](#m08) 会话历史、持久状态与记忆管理 | 3 | 8 | 4 | 0 | **15** |
| **合计** | 24 | 30 | 33 | 2 | **89** |

## 解压与使用

把总包和同名的 `.sha256` 文件放在同一目录，在 Linux 下执行以下命令。

```bash
sha256sum -c HOP-Bench-zxy-eval-40f26769.zip.sha256
unzip HOP-Bench-zxy-eval-40f26769.zip
cd harbor_tasks/m01-fin-02-kindness-7
```

单题 ZIP 解压后直接得到对应的题号目录。每题的 `README.md` 说明了运行方式和评分规则。已安装 Docker 和 Harbor 的用户可在上面的示例目录运行 `harbor run -p . -a oracle`，用参考解检查环境。

> **评测时请隔离答案。** 参考解位于 `solution/`，标准答案和评分程序位于 `tests/`。请按各题说明构建环境，只向被测智能体提供题面及允许访问的材料。

## 任务审核与改造 Skill

[下载 hop-bench-task-refactor.zip](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/main/skills/hop-bench-task-refactor.zip) · [SHA-256 校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/main/skills/hop-bench-task-refactor.zip.sha256) · [查看源码](.agents/skills/hop-bench-task-refactor/) · [阅读使用说明](.agents/skills/hop-bench-task-refactor/SKILL.md)

`hop-bench-task-refactor` 用于逐题检查原生机制触发、业务难度和不同 Harness 的表现差异。它还核对标准答案、执行图和评分规则。任务准确率按整题记 0 或 1，与轨迹完成度、顺序满足度、专注度各占 25%。

仓库内的 Skill 位于 `.agents/skills/hop-bench-task-refactor/`。如需在其他项目中使用，将 Skill ZIP 解压到目标仓库的 `.agents/skills/` 下，保留完整的 `hop-bench-task-refactor/` 目录。题目总包与 Skill 包可分别下载。

解压题目后，可在 Codex 中输入以下请求。

> 使用 $hop-bench-task-refactor 静态审核 harbor_tasks/m01-fin-02-kindness-7，检查标准答案、执行图和评分规则，列出需要实测验证的事项。

## 版本与校验

本次打包取自 `zxy-eval` 的提交 `40f267695cc8a1d14b65cc77d823e499400e76cf`。总包保留完整的 `harbor_tasks/` 目录、文件内容和脚本执行权限。题目原有署名和数据来源说明均在包内。部分题目文档提及的外部评测记录和审计报告未随题包发布。

克隆此仓库后，在根目录运行 `sha256sum -c SHA256SUMS` 即可校验题目总包、89 个单题包和 Skill 包。[校验清单](SHA256SUMS)列出了 91 个 ZIP 的 SHA-256。

## 单题下载

点击题号下载对应的 ZIP。题目标题取自各题的 `instruction.md`。“—”表示该题与上一版内容一致。

### M01

执行循环与终止控制 · 12 题

| 题号与下载链接 | 领域 | 题目 | 本次变化 |
|:---|:---|:---|:---|
| [`m01-fin-02-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-fin-02-kindness-7.zip) | 金融 | Close three incoming-transfer investigations | — |
| [`m01-fin-02-renpeng`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-fin-02-renpeng.zip) | 金融 | Close the cross-bank refund investigation | — |
| [`m01-fin-04-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-fin-04-kindness-7.zip) | 金融 | Close refund investigations | — |
| [`m01-fin-13-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-fin-13-dhtaaa123.zip) | 金融 | Close the yield-curve alert register | — |
| [`m01-med-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-med-02.zip) | 医疗 | Close the emergency lab dispatch queue | — |
| [`m01-med-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-med-05-kindness-7.zip) | 医疗 | Outpatient list closure and last-shift vacancies | 新增 |
| [`m01-med-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-med-07-fyzev.zip) | 医疗 | Close the administrative review queue | 新增 |
| [`m01-med-09-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-med-09-realxuzijun.zip) | 医疗 | Close the OP_22 reporting roster | — |
| [`m01-sec-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-sec-01.zip) | 安全 | Close the SOC evidence queue | 新增 |
| [`m01-sec-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-sec-03-kindness-7.zip) | 安全 | Reconcile the overnight alert handoff | — |
| [`m01-sec-03-renpeng`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-sec-03-renpeng.zip) | 安全 | Resolve the overnight configuration alerts | — |
| [`m01-sec-19-ricardoyang210-glitch`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m01-sec-19-ricardoyang210-glitch.zip) | 安全 | Close the 17:00 SMS quarantine desk | — |

### M03

工具授权、执行与返回控制 · 11 题

| 题号与下载链接 | 领域 | 题目 | 本次变化 |
|:---|:---|:---|:---|
| [`m03-fin-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-fin-07-fyzev.zip) | 金融 | Revalidate a scoped credit export | 修订 |
| [`m03-fin-09-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-fin-09-dhtaaa123.zip) | 金融 | Authorize or refer twelve credit packets | — |
| [`m03-med-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-med-07-kindness-7.zip) | 医疗 | Reconcile overlapping scans and binding volumes | — |
| [`m03-med-08-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-med-08-fyzev.zip) | 医疗 | Revalidate a scoped registry export | 新增 |
| [`m03-med-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-med-10-dhtaaa123.zip) | 医疗 | Review registry extract disclosures | — |
| [`m03-med-13-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-med-13-fyzev.zip) | 医疗 | Route chart amendments under rotating write grants | — |
| [`m03-med-14-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-med-14-kindness-7.zip) | 医疗 | 跨院影像补印与归档缺件追踪 | — |
| [`m03-sec-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-sec-07-fyzev.zip) | 安全 | Limit an asset extract after reassignment | 新增 |
| [`m03-sec-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-sec-15-fyzev.zip) | 安全 | Vault audit after restricted access is withdrawn | — |
| [`m03-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-sec-16-kindness-7.zip) | 安全 | 受控纸档跨库移交与见证链补核 | — |
| [`m03-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m03-sec-17-kindness-7.zip) | 安全 | 展馆录像对外交付前的双轨脱敏验收 | — |

### M04

上下文裁剪与压缩 · 20 题

| 题号与下载链接 | 领域 | 题目 | 本次变化 |
|:---|:---|:---|:---|
| [`m04-fin-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-fin-02.zip) | 金融 | Reconcile syndicated loan covenants | 新增 |
| [`m04-fin-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-fin-05-kindness-7.zip) | 金融 | Close eight linked fee statements | 修订 |
| [`m04-fin-09-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-fin-09-fyzev.zip) | 金融 | Reconcile grace-period claims and signed adjustments | — |
| [`m04-fin-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-fin-11-lh.zip) | 金融 | Set the reserve holds on eight indentures | 修订 |
| [`m04-fin-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-fin-12-lh.zip) | 金融 | Reconcile eight treasury funding desks | 新增 |
| [`m04-fin-13-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-fin-13-realxuzijun.zip) | 金融 | Reconcile a corrected sales extract | 新增 |
| [`m04-med-02-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-med-02-fyzev.zip) | 医疗 | Audit the transport register and staff the exception desk | 新增 |
| [`m04-med-09-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-med-09-realxuzijun.zip) | 医疗 | Correct the emergency reporting scope | — |
| [`m04-med-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-med-11-lh.zip) | 医疗 | Reconcile the multicenter protocol hold register | 修订 |
| [`m04-med-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-med-12-lh.zip) | 医疗 | Review the safety registry for eight monitoring dossiers | 新增 |
| [`m04-med-14-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-med-14-wrqgh.zip) | 医疗 | Reconcile the archive release register | 新增 |
| [`m04-med-hf01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-med-hf01.zip) | 医疗 | Review eight protocol indexes and allocate laboratory slots | 新增 |
| [`m04-sec-02-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-sec-02-kindness-7.zip) | 安全 | Review retention exceptions across twelve archives | — |
| [`m04-sec-06-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-sec-06-kindness-7.zip) | 安全 | Audit security review quotas across eight historical books | — |
| [`m04-sec-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-sec-11-lh.zip) | 安全 | Verify vendor service exposure and CISO exceptions | 修订 |
| [`m04-sec-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-sec-12-lh.zip) | 安全 | Corroborate signed defensive confidence reports | 新增 |
| [`m04-sec-13-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-sec-13-lh.zip) | 安全 | Reconcile cloud release freezes after a policy revision | 新增 |
| [`m04-sec-14-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-sec-14-lh.zip) | 安全 | Reconcile a fleet dispatch hold register | — |
| [`m04-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-sec-16-kindness-7.zip) | 安全 | 纸档保管期复核与共箱冻结传递 | — |
| [`m04-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m04-sec-17-kindness-7.zip) | 安全 | 跨库封签复验与同批隔离复核 | — |

### M06

异常处理与执行恢复 · 12 题

| 题号与下载链接 | 领域 | 题目 | 本次变化 |
|:---|:---|:---|:---|
| [`m06-fin-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-fin-01.zip) | 金融 | Restore a partially settled procurement run | 新增 |
| [`m06-fin-02-felix`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-fin-02-felix.zip) | 金融 | Close the interrupted FX clearing window | — |
| [`m06-fin-04-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-fin-04-felix-robot.zip) | 金融 | Close the commercial insurance recovery ledger | 修订 |
| [`m06-fin-14-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-fin-14-dhtaaa123.zip) | 金融 | Reconcile remittances after a clearing interruption | 修订 |
| [`m06-fin-18-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-fin-18-kindness-7.zip) | 金融 | 差旅垫付冲抵与重复报销追回 | 修订 |
| [`m06-med-03-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-med-03-felix-robot.zip) | 医疗 | Publish the elective surgery board | — |
| [`m06-med-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-med-10-dhtaaa123.zip) | 医疗 | Complete the interrupted site directory import | 修订 |
| [`m06-med-17-zhanghan510`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-med-17-zhanghan510.zip) | 医疗 | Reconcile interrupted hospital archive transfers | — |
| [`m06-sec-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-sec-02.zip) | 安全 | Recover the service version ledger after a lost receipt | 新增 |
| [`m06-sec-14-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-sec-14-realxuzijun.zip) | 安全 | Restore the distribution mirror index | 新增 |
| [`m06-sec-15-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-sec-15-dhtaaa123.zip) | 安全 | Reconcile a partially imported software register | 新增 |
| [`m06-sec-17-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m06-sec-17-fyzev.zip) | 安全 | Restore the alert notification ledger | — |

### M07

结果提交与完成校验 · 19 题

| 题号与下载链接 | 领域 | 题目 | 本次变化 |
|:---|:---|:---|:---|
| [`m07-fin-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-fin-01.zip) | 金融 | Sign off four-system transaction reconciliation | — |
| [`m07-fin-03-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-fin-03-felix-robot.zip) | 金融 | Certify a T+1 equity settlement and hand the packet to operations | — |
| [`m07-fin-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-fin-12-lh.zip) | 金融 | Certify a trade finance release | 修订 |
| [`m07-fin-13-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-fin-13-fyzev.zip) | 金融 | Release a dividend distribution and reconcile the receiver | — |
| [`m07-med-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-med-02.zip) | 医疗 | Publish a revised claims batch and certify the receiving ledger | 新增 |
| [`m07-med-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-med-07-kindness-7.zip) | 医疗 | Verify physical custody after a transfer revision | 新增 |
| [`m07-med-08-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-med-08-fyzev.zip) | 医疗 | Audit withdrawal certificates and witness sign-offs | 新增 |
| [`m07-med-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-med-11-lh.zip) | 医疗 | Sign the MedWatch publication register | — |
| [`m07-ops-02-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-ops-02-wrqgh.zip) | 运维 | Reconcile replica block counts | 修订 |
| [`m07-ops-03-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-ops-03-wrqgh.zip) | 运维 | Reconcile quota allocations and meter bindings | 新增 |
| [`m07-sec-01-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-01-felix-robot.zip) | 安全 | Close the two-region containment rollout | — |
| [`m07-sec-02-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-02-felix-robot.zip) | 安全 | Sign off the software release across two registries | — |
| [`m07-sec-11-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-11-fyzev.zip) | 安全 | Reconcile late sign-offs on a compliance statement | 新增 |
| [`m07-sec-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-11-lh.zip) | 安全 | Verify an asynchronous SOC disclosure before closing | 新增 |
| [`m07-sec-13-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-13-lh.zip) | 安全 | Verify the edge certificate rollout | — |
| [`m07-sec-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-15-fyzev.zip) | 安全 | IAM rollout and two-wave convergence | 修订 |
| [`m07-sec-15-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-15-wrqgh.zip) | 安全 | Reconcile regional asset inventory | 修订 |
| [`m07-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-16-kindness-7.zip) | 安全 | 展馆临时通行牌分区签发与回收核销 | 修订 |
| [`m07-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m07-sec-17-kindness-7.zip) | 安全 | 保密废纸清运分区装车与联单复核 | 修订 |

### M08

会话历史、持久状态与记忆管理 · 15 题

| 题号与下载链接 | 领域 | 题目 | 本次变化 |
|:---|:---|:---|:---|
| [`m08-fin-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-fin-01.zip) | 金融 | Carry the Helios diligence file across two shift changes | 新增 |
| [`m08-fin-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-fin-05-kindness-7.zip) | 金融 | Restore the year-end reserve ledger after a shift change | — |
| [`m08-fin-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-fin-07-fyzev.zip) | 金融 | Resume a collateral substitution across two shifts | 新增 |
| [`m08-med-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-med-03-kindness-7.zip) | 医疗 | Resume multi-period claims reconciliation | — |
| [`m08-med-04-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-med-04-kindness-7.zip) | 医疗 | Settle archive queues across two shift changes | 修订 |
| [`m08-med-07-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-med-07-realxuzijun.zip) | 医疗 | Carry scanning reservations across three shifts | 新增 |
| [`m08-med-09-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-med-09-kindness-7.zip) | 医疗 | Restore a three-shift medical records ledger | — |
| [`m08-med-16-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-med-16-realxuzijun.zip) | 医疗 | 门诊指标公开目录的分层恢复 | 修订 |
| [`m08-med-17-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-med-17-realxuzijun.zip) | 医疗 | 双指标报送批量与小样本遮盖 | 修订 |
| [`m08-med-18-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-med-18-realxuzijun.zip) | 医疗 | 医院指标报告期错位与归档卷号 | — |
| [`m08-med-19-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-med-19-realxuzijun.zip) | 医疗 | 质量报表抽查配额与补录队列 | — |
| [`m08-sec-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-sec-03-kindness-7.zip) | 安全 | Carry one custody case across three shifts | — |
| [`m08-sec-06-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-sec-06-realxuzijun.zip) | 安全 | Resume the three archive access reviews | 新增 |
| [`m08-sec-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-sec-07-kindness-7.zip) | 安全 | Restore the retention watch across two offline shifts | 新增 |
| [`m08-sec-09-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-40f26769/packages/m08-sec-09-dhtaaa123.zip) | 安全 | Reconcile tenant audit permissions across three shifts | 新增 |
