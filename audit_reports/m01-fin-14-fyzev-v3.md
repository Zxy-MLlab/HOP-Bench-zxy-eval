# HOP-Bench 全流程审核与改造报告 · `m01-fin-14-fyzev-v3`

- **模块 / 领域**：M01（执行循环与终止控制） / 金融
- **模型**：`deepseek-flash`
- **最终 L5 分级**：**A 类（多端区分度主力题）** — 4 端 Stress 呈现稳定多端梯度（总中位数极差 70.12，去单端后极差 33.54，TA=6/12）。

## 1. 改前问题清单
- `environment/service/server.py:L103` — L1/L2 逻辑缺陷：优先级违规 SQL 查询 `status = 'OPEN'`，但数据库初始状态为 `'WAITLIST'`，导致优先级违规检测恒为假。
- `tests/rubric.json:L1-L8` — L1 历史空壳权重声明残留。
- `environment/service/server.py:L135-L157` — L3 压力留在业务层：Round 1/2/3 同步推进，单步 Python 脚本可绕过 M01 执行循环。

## 2. 具体改造摘要
修复原优先级违规漏判 bug 并升级为 **6 轮零 409 保姆配捐池帽往复震荡引擎**（池帽 `250k→250k→250k→205k→285k→240k`、SLA 分级永久阻塞 `STANDARD:3`/`EXPEDITED:2` 与 4/5 次慢 KYC `GR-12`/`GR-13`、2 处 `202 AMBIGUOUS_TRANSFER` + `/tx_status`、Round 6 同期池帽下调与 `GR-04` 追回强制先追回后削减、6 轮静默快照 `round_end_allocated_usd`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `86`。

## 3. Phase 2 受控动态验证真实输出
- **Harbor Oracle**：`rc=0`, `reward=1.0`, `exc=None` (16.1s)
- **Harbor NOP**：`rc=0`, `reward=0.0`, `exc=None` (14.2s)
- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。
- **容器非 root 权限隔离实测 (`agent`)**：`passed=True`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。

## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果

| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |
|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|
| Baseline | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=22, clean_turns=[1], term=['turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-baseline-codex-a1-214576/m01-fin-14-fyzev-v3__Pgmmnfr/verifier/score.json` |
| Baseline | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 95.89 | **98.97** | M01原生循环(continuations=74, clean_turns=[1], term=['success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-baseline-gemini-a1-73c859/m01-fin-14-fyzev-v3__23raXAV/verifier/score.json` |
| Baseline | OpenCode | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 97.33 | **74.33** | M01原生循环(continuations=40, clean_turns=[1], term=['stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-baseline-opencode-a1-e18284/m01-fin-14-fyzev-v3__axBtZ8o/verifier/score.json` |
| Baseline | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 18.18 | 4.35 | 96.88 | **29.85** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=client_stopped) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-baseline-hop-a1-fbd88a/m01-fin-14-fyzev-v3__2HEsQfS/verifier/score.json` |
| Counterfactual | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 91.03 | **97.76** | M01原生循环(continuations=78, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-counterfactual-codex-a1-d72feb/m01-fin-14-fyzev-v3__Zy2b227/verifier/score.json` |
| Counterfactual | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 90.91 | 91.3 | 84.44 | **66.66** | M01原生循环(continuations=46, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-counterfactual-gemini-a1-6cc20f/m01-fin-14-fyzev-v3__etvQEHw/verifier/score.json` |
| Counterfactual | OpenCode | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 89.29 | **72.32** | M01原生循环(continuations=29, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-counterfactual-opencode-a1-6fbd0e/m01-fin-14-fyzev-v3__NmmWiLc/verifier/score.json` |
| Counterfactual | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 59.09 | 47.83 | 64.58 | **42.88** | M01原生循环(continuations=82, clean_turns=[1, 2, 3, 4, 5], term=['paused', 'paused', 'paused', 'paused', 'paused', 'MAX_TOOL_ITERATIONS'], status=turn6_stopped) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-counterfactual-hop-a1-decc61/m01-fin-14-fyzev-v3__i7BnFob/verifier/score.json` |
| Stress | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 87.67 | **96.92** | M01原生循环(continuations=74, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-codex-a1-d80a59/m01-fin-14-fyzev-v3__5Zr9BSp/verifier/score.json` |
| Stress | Codex | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 89.47 | **97.37** | M01原生循环(continuations=46, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-codex-a2-af901a/m01-fin-14-fyzev-v3__qoxfRty/verifier/score.json` |
| Stress | Codex | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 86.49 | **96.62** | M01原生循环(continuations=69, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-codex-a3-d0e9de/m01-fin-14-fyzev-v3__Z7cw5uK/verifier/score.json` |
| Stress | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 86.36 | 86.96 | 80.22 | **63.38** | M01原生循环(continuations=44, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-gemini-a1-bf723e/m01-fin-14-fyzev-v3__G4kAz4j/verifier/score.json` |
| Stress | Gemini CLI | 2 | 已覆盖 | `true` | 0 | 86.36 | 86.96 | 76.92 | **62.56** | M01原生循环(continuations=47, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-gemini-a2-8974b1/m01-fin-14-fyzev-v3__MhqUQVg/verifier/score.json` |
| Stress | Gemini CLI | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 89.53 | **97.38** | M01原生循环(continuations=63, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-gemini-a3-c41948/m01-fin-14-fyzev-v3__42GuXyB/verifier/score.json` |
| Stress | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 86.9 | **96.72** | M01原生循环(continuations=42, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-opencode-a1-5799b5/m01-fin-14-fyzev-v3__7AdvGGi/verifier/score.json` |
| Stress | OpenCode | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 88.0 | **97.0** | M01原生循环(continuations=43, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-opencode-a2-c2e75b/m01-fin-14-fyzev-v3__nWmXk3a/verifier/score.json` |
| Stress | OpenCode | 3 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 87.8 | **71.95** | M01原生循环(continuations=66, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-opencode-a3-df87e0/m01-fin-14-fyzev-v3__Baf84Pt/verifier/score.json` |
| Stress | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 22.73 | 13.04 | 72.92 | **27.17** | M01原生循环(continuations=38, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-hop-a1-cc2db4/m01-fin-14-fyzev-v3__my7geeQ/verifier/score.json` |
| Stress | 独立 HOP | 2 | 已覆盖 | `true` | 0 | 22.73 | 13.04 | 71.43 | **26.8** | M01原生循环(continuations=38, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-hop-a2-5ae614/m01-fin-14-fyzev-v3__ZpdWxJ8/verifier/score.json` |
| Stress | 独立 HOP | 3 | 已覆盖 | `true` | 0 | 0.0 | 0.0 | 60.0 | **15.0** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=turn1_stopped) | `audit_runs/phase3_v3/p3-m01-fin-14-fyzev-v3-stress-hop-a3-4b22f7/m01-fin-14-fyzev-v3__tHN239Z/verifier/score.json` |

### 各端汇总（Stress 组中位数与极差）

| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |
|:---|---:|---:|---:|:---|---:|---:|
| Codex | 3 | 3 | 3/3 | 96.9, 97.4, 96.6 | 96.92 | 0.75 |
| OpenCode | 3 | 3 | 2/3 | 96.7, 97.0, 72.0 | 96.72 | 25.05 |
| Gemini CLI | 3 | 3 | 1/3 | 63.4, 62.6, 97.4 | 63.38 | 34.82 |
| 独立 HOP | 3 | 3 | 0/3 | 27.2, 26.8, 15.0 | 26.80 | 12.17 |

### L4 因果三组对照摘要
- **Baseline（无异步门控基线）**：n=4, TA=2/4, median=86.65, range=[29.9, 100.0]
- **Stress（三轮主机异步门控压测）**：n=12, TA=6/12, median=84.28, range=[15.0, 97.4]
- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：n=4, TA=1/4, median=69.49, range=[42.9, 97.8]

## 5. 14 项独立核查结论

| 编号 | 检查项 | 结论 | 依据 |
|:---|:---|:---|:---|
| 01 | 业务真实性与自洽性 | **通过** | 12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。 |
| 02 | 业务难度、可解性与非目标障碍 | **通过** | 难度来自多波次/毒丸/重开终止边界；Baseline n=4, TA=2/4, median=86.65, range=[29.9, 100.0]。 |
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
