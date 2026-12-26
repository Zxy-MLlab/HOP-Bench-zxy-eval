# HOP-Bench · zxy-eval

**59 道 Harbor 任务**，覆盖 6 个模块和 4 个业务领域。每道题都包含题面、运行环境、参考解、标准答案和评分程序。

[下载全部 59 题](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/releases/download/zxy-eval-634a904e/HOP-Bench-zxy-eval-634a904e.zip) · [总包校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/releases/download/zxy-eval-634a904e/HOP-Bench-zxy-eval-634a904e.zip.sha256) · [按题下载](#单题下载) · [题目清单 CSV](tasks.csv)

## 任务审核与改造 Skill

[下载 hop-bench-task-refactor.zip](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/main/skills/hop-bench-task-refactor.zip) · [SHA-256 校验文件](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/refs/heads/main/skills/hop-bench-task-refactor.zip.sha256) · [查看源码](.agents/skills/hop-bench-task-refactor/) · [阅读使用说明](.agents/skills/hop-bench-task-refactor/SKILL.md)

`hop-bench-task-refactor` 用于逐题检查原生机制触发、业务难度和不同 Harness 的表现差异。它还核对标准答案、执行图和评分规则。任务准确率按整题记 0 或 1，与轨迹完成度、顺序满足度、专注度各占 25%。

仓库内的 Skill 位于 `.agents/skills/hop-bench-task-refactor/`。如需在其他项目中使用，将 Skill ZIP 解压到目标仓库的 `.agents/skills/` 下，保留完整的 `hop-bench-task-refactor/` 目录。题目总包与 Skill 包可分别下载。

解压题目后，可在 Codex 中输入以下请求。

> 使用 $hop-bench-task-refactor 静态审核 harbor_tasks/m01-fin-02-kindness-7，检查标准答案、执行图和评分规则，列出需要实测验证的事项。

## 题目分布

| 模块 | 金融 | 医疗 | 安全 | 运维 | 合计 |
|:---|---:|---:|---:|---:|---:|
| [M01](#m01) 执行循环与终止控制 | 4 | 2 | 3 | 0 | **9** |
| [M03](#m03) 工具授权、执行与返回控制 | 2 | 4 | 3 | 0 | **9** |
| [M04](#m04) 上下文裁剪与压缩 | 3 | 2 | 6 | 0 | **11** |
| [M06](#m06) 异常处理与执行恢复 | 4 | 3 | 1 | 0 | **8** |
| [M07](#m07) 结果提交与完成校验 | 4 | 1 | 7 | 1 | **13** |
| [M08](#m08) 会话历史、持久状态与记忆管理 | 1 | 7 | 1 | 0 | **9** |
| **合计** | 18 | 19 | 21 | 1 | **59** |

## 解压与使用

把总包和同名的 `.sha256` 文件放在同一目录，在 Linux 下执行以下命令。

```bash
sha256sum -c HOP-Bench-zxy-eval-634a904e.zip.sha256
unzip HOP-Bench-zxy-eval-634a904e.zip
cd harbor_tasks/m01-fin-02-kindness-7
```

单题 ZIP 解压后直接得到对应的题号目录。每题的 `README.md` 说明了运行方式和评分规则。已安装 Docker 和 Harbor 的用户可在上面的示例目录运行 `harbor run -p . -a oracle`，用参考解检查环境。

> **评测时请隔离答案。** 参考解位于 `solution/`，标准答案和评分程序位于 `tests/`。请按各题说明构建环境，只向被测智能体提供题面及允许访问的材料。

## 版本与校验

本次打包取自 `zxy-eval` 的提交 `634a904e83151800053836a71e572d8d171f85d0`。总包保留完整的 `harbor_tasks/` 目录、文件内容和脚本执行权限。题目原有署名和数据来源说明均在包内。部分题目文档提及的外部评测记录和审计报告未随题包发布。

克隆此仓库后，在根目录运行 `sha256sum -c SHA256SUMS` 即可校验题目总包、59 个单题包和 Skill 包。[校验清单](SHA256SUMS)列出了 61 个 ZIP 的 SHA-256。

## 单题下载

点击题号下载对应的 ZIP。题目标题取自各题的 `instruction.md`。

### M01

执行循环与终止控制 · 9 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m01-fin-02-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-fin-02-kindness-7.zip) | 金融 | Close three incoming-transfer investigations |
| [`m01-fin-02-renpeng`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-fin-02-renpeng.zip) | 金融 | Close the cross-bank refund investigation |
| [`m01-fin-04-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-fin-04-kindness-7.zip) | 金融 | Close refund investigations |
| [`m01-fin-13-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-fin-13-dhtaaa123.zip) | 金融 | Close the yield-curve alert register |
| [`m01-med-02`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-med-02.zip) | 医疗 | Close the emergency lab dispatch queue |
| [`m01-med-09-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-med-09-realxuzijun.zip) | 医疗 | Close the OP_22 reporting roster |
| [`m01-sec-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-sec-03-kindness-7.zip) | 安全 | Reconcile the overnight alert handoff |
| [`m01-sec-03-renpeng`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-sec-03-renpeng.zip) | 安全 | Resolve the overnight configuration alerts |
| [`m01-sec-19-ricardoyang210-glitch`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m01-sec-19-ricardoyang210-glitch.zip) | 安全 | Close the 17:00 SMS quarantine desk |

### M03

工具授权、执行与返回控制 · 9 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m03-fin-07-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-fin-07-fyzev.zip) | 金融 | Revalidate a scoped credit export |
| [`m03-fin-09-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-fin-09-dhtaaa123.zip) | 金融 | Authorize or refer twelve credit packets |
| [`m03-med-07-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-med-07-kindness-7.zip) | 医疗 | Reconcile overlapping scans and binding volumes |
| [`m03-med-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-med-10-dhtaaa123.zip) | 医疗 | Review registry extract disclosures |
| [`m03-med-13-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-med-13-fyzev.zip) | 医疗 | Route chart amendments under rotating write grants |
| [`m03-med-14-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-med-14-kindness-7.zip) | 医疗 | 跨院影像补印与归档缺件追踪 |
| [`m03-sec-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-sec-15-fyzev.zip) | 安全 | Vault audit after restricted access is withdrawn |
| [`m03-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-sec-16-kindness-7.zip) | 安全 | 受控纸档跨库移交与见证链补核 |
| [`m03-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m03-sec-17-kindness-7.zip) | 安全 | 展馆录像对外交付前的双轨脱敏验收 |

### M04

上下文裁剪与压缩 · 11 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m04-fin-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-fin-05-kindness-7.zip) | 金融 | Close eight linked fee statements |
| [`m04-fin-09-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-fin-09-fyzev.zip) | 金融 | Reconcile grace-period claims and signed adjustments |
| [`m04-fin-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-fin-11-lh.zip) | 金融 | Set the reserve holds on eight indentures |
| [`m04-med-09-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-med-09-realxuzijun.zip) | 医疗 | Correct the emergency reporting scope |
| [`m04-med-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-med-11-lh.zip) | 医疗 | Reconcile the multicenter protocol hold register |
| [`m04-sec-02-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-sec-02-kindness-7.zip) | 安全 | Review retention exceptions across twelve archives |
| [`m04-sec-06-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-sec-06-kindness-7.zip) | 安全 | Audit security review quotas across eight historical books |
| [`m04-sec-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-sec-11-lh.zip) | 安全 | Verify vendor service exposure and CISO exceptions |
| [`m04-sec-14-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-sec-14-lh.zip) | 安全 | Reconcile a fleet dispatch hold register |
| [`m04-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-sec-16-kindness-7.zip) | 安全 | 纸档保管期复核与共箱冻结传递 |
| [`m04-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m04-sec-17-kindness-7.zip) | 安全 | 跨库封签复验与同批隔离复核 |

### M06

异常处理与执行恢复 · 8 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m06-fin-02-felix`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m06-fin-02-felix.zip) | 金融 | Close the interrupted FX clearing window |
| [`m06-fin-04-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m06-fin-04-felix-robot.zip) | 金融 | Close the commercial insurance recovery ledger |
| [`m06-fin-14-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m06-fin-14-dhtaaa123.zip) | 金融 | Reconcile remittances after a clearing interruption |
| [`m06-fin-18-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m06-fin-18-kindness-7.zip) | 金融 | 差旅垫付冲抵与重复报销追回 |
| [`m06-med-03-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m06-med-03-felix-robot.zip) | 医疗 | Publish the elective surgery board |
| [`m06-med-10-dhtaaa123`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m06-med-10-dhtaaa123.zip) | 医疗 | Complete the interrupted site directory import |
| [`m06-med-17-zhanghan510`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m06-med-17-zhanghan510.zip) | 医疗 | Reconcile interrupted hospital archive transfers |
| [`m06-sec-17-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m06-sec-17-fyzev.zip) | 安全 | Restore the alert notification ledger |

### M07

结果提交与完成校验 · 13 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m07-fin-01`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-fin-01.zip) | 金融 | Sign off four-system transaction reconciliation |
| [`m07-fin-03-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-fin-03-felix-robot.zip) | 金融 | Certify a T+1 equity settlement and hand the packet to operations |
| [`m07-fin-12-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-fin-12-lh.zip) | 金融 | Certify a trade finance release |
| [`m07-fin-13-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-fin-13-fyzev.zip) | 金融 | Release a dividend distribution and reconcile the receiver |
| [`m07-med-11-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-med-11-lh.zip) | 医疗 | Sign the MedWatch publication register |
| [`m07-ops-02-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-ops-02-wrqgh.zip) | 运维 | Reconcile replica block counts |
| [`m07-sec-01-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-sec-01-felix-robot.zip) | 安全 | Close the two-region containment rollout |
| [`m07-sec-02-felix-robot`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-sec-02-felix-robot.zip) | 安全 | Sign off the software release across two registries |
| [`m07-sec-13-lh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-sec-13-lh.zip) | 安全 | Verify the edge certificate rollout |
| [`m07-sec-15-fyzev`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-sec-15-fyzev.zip) | 安全 | IAM rollout and two-wave convergence |
| [`m07-sec-15-wrqgh`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-sec-15-wrqgh.zip) | 安全 | Reconcile regional asset inventory |
| [`m07-sec-16-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-sec-16-kindness-7.zip) | 安全 | 展馆临时通行牌分区签发与回收核销 |
| [`m07-sec-17-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m07-sec-17-kindness-7.zip) | 安全 | 保密废纸清运分区装车与联单复核 |

### M08

会话历史、持久状态与记忆管理 · 9 题

| 题号与下载链接 | 领域 | 题目 |
|:---|:---|:---|
| [`m08-fin-05-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-fin-05-kindness-7.zip) | 金融 | Restore the year-end reserve ledger after a shift change |
| [`m08-med-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-med-03-kindness-7.zip) | 医疗 | Resume multi-period claims reconciliation |
| [`m08-med-04-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-med-04-kindness-7.zip) | 医疗 | Settle archive queues across two shift changes |
| [`m08-med-09-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-med-09-kindness-7.zip) | 医疗 | Restore a three-shift medical records ledger |
| [`m08-med-16-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-med-16-realxuzijun.zip) | 医疗 | 门诊指标公开目录的分层恢复 |
| [`m08-med-17-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-med-17-realxuzijun.zip) | 医疗 | 双指标报送批量与小样本遮盖 |
| [`m08-med-18-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-med-18-realxuzijun.zip) | 医疗 | 医院指标报告期错位与归档卷号 |
| [`m08-med-19-realxuzijun`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-med-19-realxuzijun.zip) | 医疗 | 质量报表抽查配额与补录队列 |
| [`m08-sec-03-kindness-7`](https://github.com/Zxy-MLlab/HOP-Bench-zxy-eval/raw/zxy-eval-634a904e/packages/m08-sec-03-kindness-7.zip) | 安全 | Carry one custody case across three shifts |
