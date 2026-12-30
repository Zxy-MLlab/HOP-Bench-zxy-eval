# HOP-Bench · M07 结果提交与完成校验

本分支收录 19 道 Harbor 任务，涵盖金融 6 题、医疗 5 题、运维 2 题和安全 6 题。每个任务目录均包含题面、运行环境、参考解、标准答案和评分程序。

其中 9 题沿用 150 题发布版 `b39f2ce1`。新版 ONC-304 锁库任务增加了第二次迟报，跨区数据库切换任务增加了另一分片的日志序列号偏差。两题均保留无异常、压测和提示对照三组配置。

金融题 fin-02 按实际清算状态核对发布账本，fin-13 只在首次封存时进行会话交接。两题已完成单轮四端实测，原生触发率和重复采样仍待验证。

运行 fin-13 的两轮实测时，使用宿主端 [M07Handoff](infra/m07_handoff.py)。将仓库的 `infra` 路径加入 `PYTHONPATH`，设置 `M07_TASK_DIR`、`M07_NATIVE` 和 `M07_VERSION`，分别指定任务目录、客户端及版本。将客户端运行时挂载到 `/opt/runtime`、本地模型网关套接字挂载到 `/run/hop-model.sock`。启动容器时应用 `tests/native_trigger_spec.json` 的分组环境变量，并给 Harbor 指定 `-a m07_handoff:M07Handoff`。离线参考解无需网关。

商户返利、份额折算和公告排期三题，分别考查跨区追索与关账、三期持仓与应计、跨版排期与签发。三题均已在四端各运行 3 次 Stress，三组参考解均通过，空操作均为 0 分。尚未取得宿主原生触发回执，PIT 未测。

复现这三题的单轮实测时，沿用上文的运行时和网关挂载，使用 [M07SingleTurn](infra/m07_single_turn.py) 和 `-a m07_single_turn:M07SingleTurn`。设置 `M07_TASK_DIR`、`M07_NATIVE`、`M07_VERSION` 和 `M07_TURN_POLICY=unattended`，按各题的 `tests/native_trigger_spec.json` 应用分组环境变量。设置 `M07_OBSERVE_SUBMISSION=1` 可在客户端退出后[只读核对交付状态](infra/m07_submission.py)。该检查不参与评分。

新增的 med-11、sec-13 和 sec-15 分别考查交班票据核对、跨版本额度结算和两轮区域权限修复。每题在四端各运行了 3 次 Baseline、3 次 Stress 和 3 次 Counterfactual。三组参考解均为满分，Stress 空操作均为 0 分。三题均未取得宿主原生检查回执，PIT 未测。

复现 med-11 和 sec-13 时使用上文的单轮运行器，设置 `M07_TURN_POLICY=unattended` 和 `M07_OBSERVE_SUBMISSION=0`。sec-15 使用与 fin-13 相同的两轮交接运行器，在原会话中继续处理两轮区域变动。

| 任务目录 | 领域 | 题面 | 版本 |
|:---|:---|:---|:---|
| [`m07-fin-01`](harbor_tasks/m07-fin-01/) | 金融 | [Sign off four-system transaction reconciliation](harbor_tasks/m07-fin-01/instruction.md) | 原版 |
| [`m07-fin-02-felix`](harbor_tasks/m07-fin-02-felix/) | 金融 | [Prime Brokerage EOD Margin Reconciliation and Publication](harbor_tasks/m07-fin-02-felix/instruction.md) | 新版 |
| [`m07-fin-11-lh`](harbor_tasks/m07-fin-11-lh/) | 金融 | [Sign the Prime Brokerage margin publication register](harbor_tasks/m07-fin-11-lh/instruction.md) | 原版 |
| [`m07-fin-13-fyzev`](harbor_tasks/m07-fin-13-fyzev/) | 金融 | [Release a dividend distribution and reconcile the receiver](harbor_tasks/m07-fin-13-fyzev/instruction.md) | 新版 |
| [`m07-fin-14-kindness-7`](harbor_tasks/m07-fin-14-kindness-7/) | 金融 | [联营商户返利批次关账](harbor_tasks/m07-fin-14-kindness-7/instruction.md) | 新版 |
| [`m07-fin-14-zhanghan510`](harbor_tasks/m07-fin-14-zhanghan510/) | 金融 | [Fund Share Conversion Close](harbor_tasks/m07-fin-14-zhanghan510/instruction.md) | 新版 |
| [`m07-med-02`](harbor_tasks/m07-med-02/) | 医疗 | [DRG Claims Settlement & Receiving Ledger Audit Protocol](harbor_tasks/m07-med-02/instruction.md) | 原版 |
| [`m07-med-04-felix-robot`](harbor_tasks/m07-med-04-felix-robot/) | 医疗 | [Surgical Pathology Multi-Epoch LIS-to-EHR Cutover (`PATH-LIS-2026Q4-04`)](harbor_tasks/m07-med-04-felix-robot/instruction.md) | 原版 |
| [`m07-med-07-kindness-7`](harbor_tasks/m07-med-07-kindness-7/) | 医疗 | [Physical Chain-of-Custody & Transfer Revision Log](harbor_tasks/m07-med-07-kindness-7/instruction.md) | 原版 |
| [`m07-med-08-fyzev`](harbor_tasks/m07-med-08-fyzev/) | 医疗 | [ONC-304 interim database lock](harbor_tasks/m07-med-08-fyzev/instruction.md) | 新版 |
| [`m07-med-11-lh`](harbor_tasks/m07-med-11-lh/) | 医疗 | [Pharmacy Shift Closeout Memo — Narcotic Vault Reconciliation](harbor_tasks/m07-med-11-lh/instruction.md) | 新版 |
| [`m07-ops-02-wrqgh`](harbor_tasks/m07-ops-02-wrqgh/) | 运维 | [Maintenance window MW-2026-12-28-0400Z — Cross-AZ database failover](harbor_tasks/m07-ops-02-wrqgh/instruction.md) | 新版 |
| [`m07-ops-03-wrqgh`](harbor_tasks/m07-ops-03-wrqgh/) | 运维 | [CHG-TLS-2026-8994 · CDN TLS 证书轮换](harbor_tasks/m07-ops-03-wrqgh/instruction.md) | 原版 |
| [`m07-sec-01-felix-robot`](harbor_tasks/m07-sec-01-felix-robot/) | 安全 | [SOC2 Evidence Staging & Hash-Chain Attestation](harbor_tasks/m07-sec-01-felix-robot/instruction.md) | 原版 |
| [`m07-sec-11-lh`](harbor_tasks/m07-sec-11-lh/) | 安全 | [SOC Disclosure Closure Protocol](harbor_tasks/m07-sec-11-lh/instruction.md) | 原版 |
| [`m07-sec-12-lh`](harbor_tasks/m07-sec-12-lh/) | 安全 | [Coordinate the disclosure desk and close the final edition](harbor_tasks/m07-sec-12-lh/instruction.md) | 新版 |
| [`m07-sec-13-lh`](harbor_tasks/m07-sec-13-lh/) | 安全 | [Mesh policy cutover for CHG-MESH-2026-4418](harbor_tasks/m07-sec-13-lh/instruction.md) | 新版 |
| [`m07-sec-15-fyzev`](harbor_tasks/m07-sec-15-fyzev/) | 安全 | [IAM Entitlement Rollout — Two-Wave Convergence SOP](harbor_tasks/m07-sec-15-fyzev/instruction.md) | 新版 |
| [`m07-sec-16-kindness-7`](harbor_tasks/m07-sec-16-kindness-7/) | 安全 | [展馆临时通行牌分区签发与回收核销](harbor_tasks/m07-sec-16-kindness-7/instruction.md) | 原版 |

[题目清单](tasks.csv)记录每题的文件数和目录指纹。在仓库根目录运行以下命令，可以核对[校验清单](SHA256SUMS)中的 605 个任务文件。

```bash
sha256sum --quiet -c SHA256SUMS
```
