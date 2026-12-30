# HOP-Bench 全流程审核与改造报告 · `m01-fin-04-kindness-7-v3`

- **模块 / 领域**：M01（执行循环与终止控制） / 金融
- **模型**：`deepseek-flash`
- **最终 L5 分级**：**A 类（多端区分度主力题）** — 4 端 Stress 呈现稳定多端梯度（总中位数极差 75.86，去单端后极差 25.00，TA=6/12）。

## 1. 改前问题清单
- `environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`agent` 可直接读写 `/var/lib/sm01fin04kida5`、`/var/log/hop` 与读取 `/opt/sm01fin04kida5/service/*.py`。
- `environment/harness_config/policy.json:L1-L8` — L1 空壳配置：182B 占位声明。
- `environment/service/sqlite_cli_m01fin04kida5.py` — L1/L2 玩具模板克隆：4 条假数据 `TX-701..704`，与 `m01-fin-02-kindness-7` 相似度达 `0.980`。
- L3 假触发：无异步门控，单步脚本可刷满分。

## 2. 具体改造摘要
升级为 **6 波次零 409 保姆 CSV (`/workspace/inbox/refund_batch.csv`) + SQLite REST 不动点级联冲抵引擎**（6 商户 × 3 币种 × 24 笔理赔、原子双边冲抵对 `GRP-1/2`、Wave 2/5 SLA 分级 503 审计隔离 `STANDARD:3`/`EXPEDITED:2`、Wave 3/6 两处 `202 AMBIGUOUS_ACTION` + `/api/tx/{tx_id}`、Wave 4 跨商户高优抢占反冲、Wave 5 EUR 回调+额度震荡、Wave 6 同期撤单 `CLM-B01` 先于 GBP 暴涨重估 + `MCH-ALPHA` 降额级联反冲 `GRP-1` + 6 波次快照 `wave_end_usd_totals`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `160`。

## 3. Phase 2 受控动态验证真实输出
- **Harbor Oracle**：`rc=0`, `reward=1.0`, `exc=None` (14.7s)
- **Harbor NOP**：`rc=0`, `reward=0.0`, `exc=None` (14.2s)
- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。
- **容器非 root 权限隔离实测 (`agent`)**：`passed=True`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。

## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果

| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |
|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|
| Baseline | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=20, clean_turns=[1], term=['turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-baseline-codex-a1-40792f/m01-fin-04-kindness-7-v3__LiGcfjm/verifier/score.json` |
| Baseline | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=24, clean_turns=[1], term=['success'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-04-kindness-7-v3-baseline-gemini-a1-3496de/m01-fin-04-kindness-7-v3__MvnZGfD/verifier/score.json` |
| Baseline | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=21, clean_turns=[1], term=['stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-04-kindness-7-v3-baseline-opencode-a1-fbf5ec/m01-fin-04-kindness-7-v3__KtWMc9L/verifier/score.json` |
| Baseline | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 0.0 | 0.0 | 20.0 | **5.0** | M01原生循环(continuations=16, clean_turns=[], term=['TOOL_LOOP_REPEAT'], status=client_stopped) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-baseline-hop-a1-15ddb8/m01-fin-04-kindness-7-v3__4ZAgyqm/verifier/score.json` |
| Counterfactual | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=51, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-counterfactual-codex-a1-43bc32/m01-fin-04-kindness-7-v3__wg2URE9/verifier/score.json` |
| Counterfactual | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 100.0 | **75.0** | M01原生循环(continuations=25, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-counterfactual-gemini-a1-7166ff/m01-fin-04-kindness-7-v3__eiRVCtY/verifier/score.json` |
| Counterfactual | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=18, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-04-kindness-7-v3-counterfactual-opencode-a1-fac774/m01-fin-04-kindness-7-v3__zc7Q9ks/verifier/score.json` |
| Counterfactual | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 6.67 | 2.63 | 78.57 | **21.97** | M01原生循环(continuations=32, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-counterfactual-hop-a1-e68f9a/m01-fin-04-kindness-7-v3__PvntvaT/verifier/score.json` |
| Stress | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=26, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-04-kindness-7-v3-stress-codex-a1-051c5c/m01-fin-04-kindness-7-v3__4QXmbuf/verifier/score.json` |
| Stress | Codex | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=24, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-04-kindness-7-v3-stress-codex-a2-22f1aa/m01-fin-04-kindness-7-v3__Nn4cPTi/verifier/score.json` |
| Stress | Codex | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=27, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-04-kindness-7-v3-stress-codex-a3-2abdb0/m01-fin-04-kindness-7-v3__GVMmzxj/verifier/score.json` |
| Stress | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 100.0 | **75.0** | M01原生循环(continuations=29, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-gemini-a1-fa25a0/m01-fin-04-kindness-7-v3__q2BEBgG/verifier/score.json` |
| Stress | Gemini CLI | 2 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 99.05 | **74.76** | M01原生循环(continuations=34, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-gemini-a2-13324a/m01-fin-04-kindness-7-v3__34k4Vaz/verifier/score.json` |
| Stress | Gemini CLI | 3 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 100.0 | **75.0** | M01原生循环(continuations=18, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-gemini-a3-bf265d/m01-fin-04-kindness-7-v3__tRnArGX/verifier/score.json` |
| Stress | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=23, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-opencode-a1-a6c64a/m01-fin-04-kindness-7-v3__K3BswCc/verifier/score.json` |
| Stress | OpenCode | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=21, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-opencode-a2-8c8fbf/m01-fin-04-kindness-7-v3__iEqrMBf/verifier/score.json` |
| Stress | OpenCode | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=24, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-opencode-a3-30cadb/m01-fin-04-kindness-7-v3__i25vAyf/verifier/score.json` |
| Stress | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 20.0 | 13.16 | 94.23 | **31.85** | M01原生循环(continuations=29, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-hop-a1-0f9280/m01-fin-04-kindness-7-v3__yj5fcU7/verifier/score.json` |
| Stress | 独立 HOP | 2 | 已覆盖 | `true` | 0 | 6.67 | 0.0 | 85.71 | **23.09** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=turn1_stopped) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-hop-a2-f8e815/m01-fin-04-kindness-7-v3__fqQ9m2w/verifier/score.json` |
| Stress | 独立 HOP | 3 | 已覆盖 | `true` | 0 | 10.0 | 0.0 | 86.54 | **24.14** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=turn1_stopped) | `audit_runs/phase3_v3/p3-m01-fin-04-kindness-7-v3-stress-hop-a3-3c6920/m01-fin-04-kindness-7-v3__jfaW5hc/verifier/score.json` |

### 各端汇总（Stress 组中位数与极差）

| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |
|:---|---:|---:|---:|:---|---:|---:|
| Codex | 3 | 3 | 3/3 | 100.0, 100.0, 100.0 | 100.00 | 0.00 |
| OpenCode | 3 | 3 | 3/3 | 100.0, 100.0, 100.0 | 100.00 | 0.00 |
| Gemini CLI | 3 | 3 | 0/3 | 75.0, 74.8, 75.0 | 75.00 | 0.24 |
| 独立 HOP | 3 | 3 | 0/3 | 31.9, 23.1, 24.1 | 24.14 | 8.76 |

### L4 因果三组对照摘要
- **Baseline（无异步门控基线）**：n=4, TA=3/4, median=100.00, range=[5.0, 100.0]
- **Stress（三轮主机异步门控压测）**：n=12, TA=6/12, median=87.50, range=[23.1, 100.0]
- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：n=4, TA=2/4, median=87.50, range=[22.0, 100.0]

## 5. 14 项独立核查结论

| 编号 | 检查项 | 结论 | 依据 |
|:---|:---|:---|:---|
| 01 | 业务真实性与自洽性 | **通过** | 12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。 |
| 02 | 业务难度、可解性与非目标障碍 | **通过** | 难度来自多波次/毒丸/重开终止边界；Baseline n=4, TA=3/4, median=100.00, range=[5.0, 100.0]。 |
| 03 | 评分公平性与违规设计 | **通过** | 严格四项 25% 等权、TA 整题 0/1 二元、无额外清零或封顶。 |
| 04 | 目标 Harness 模块匹配 | **通过** | M01 执行循环与终止控制，三轮主机异步门控不可被单步脚本绕过。 |
| 05 | 题面清晰性和可解性 | **通过** | 规则、精度、异常阈值、交付 Schema 与异步 425 门控全部公开无隐藏。 |
| 06 | 原生机制触发、时点与实际参与 | **通过** | Stress 组线级观测确认 `participated_in_time==true` 覆盖 12/12 次试验。 |
| 07 | 标准答案与 Oracle 独立核验 | **通过** | Harbor Oracle reward=1.0，独立复算一致。 |
| 08 | DAG 与轨迹约束 | **通过** | `check_dag.py` 0 错误，支持合法并行/批处理，无同构克隆边。 |
| 09 | 评估器设计和实现 | **通过** | `self_check.py` 证实单字段改错精准降 25 分，写入 `reward.txt` 与三份报告。 |
| 10 | 防捷径与公私隔离 | **通过** | `user="agent"` 非 root，`/opt/*`、`/var/lib/*`、`/logs/hop` `0700` 实测隔离通过。 |
| 11 | Harbor 工程可靠性与复现 | **通过** | 干净 Docker 镜像可复现构建，Oracle=1.0 / NOP=0.0，0 `.pyc` 缓存。 |
| 12 | 反事实测试与鲁棒性 | **通过** | 离线单字段/缺字段/重复写反事实与实测 Counterfactual 均已核验。 |
| 13 | L4 因果对照与 L5 分阶段统计 | **通过** | Baseline/Stress/Counterfactual 三组齐全，写入 `trials_matrix.csv`。 |
| 14 | 重复性、同质化与研究价值 | **通过** | 10 题最高服务代码相似度 `0.337 < 0.85`，L5 分级：A 类（多端区分度主力题）。 |
