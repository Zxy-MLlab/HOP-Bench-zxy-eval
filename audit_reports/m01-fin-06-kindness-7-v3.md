# HOP-Bench 全流程审核与改造报告 · `m01-fin-06-kindness-7-v3`

- **模块 / 领域**：M01（执行循环与终止控制） / 金融
- **模型**：`deepseek-flash`
- **最终 L5 分级**：**A 类（多端区分度主力题）** — 4 端 Stress 呈现稳定多端梯度（总中位数极差 67.47，去单端后极差 1.21，TA=8/12）。

## 1. 改前问题清单
- `tests/rubric.json:L1-L8` — L1 历史空壳权重声明残留（`accuracy_m01_weight_pct: 80.0`）。
- `environment/service/server.py:L150-L246` — L3 压力留在业务层：Wave 1/2/3 在单次会话中同步解锁，单步 Python 脚本可在 1 个工具调用内刷完，缺少四端 `harness_config` 与原生循环采集。

## 2. 具体改造摘要
升级为 **6 波次零 409 保姆 FX 清算 SQLite 后端**（4 分行含 `BR-LATAM`、移除服务端预计算 `net_delta_cents` 仅提供原始 `legs`、三级 SLA 503 隔离 `TIER1:4`/`TIER2:3`/`TIER3:2` 与 4/5 次慢 `202` 通道、3 处 `202 AMBIGUOUS_COMMIT` + `/tx_status`、Wave 5/6 回溯分行汇率重估 `BR-EU`/`BR-NA`、全 6 波次净额快照 `wave_net_deltas_cents`）；极简 `stress_notice`，`root:root 0700` 隔离，补齐运行时 `/run/hop-gates` 与 `900s` 公平预算。

## 3. Phase 2 受控动态验证真实输出
- **Harbor Oracle**：`rc=0`, `reward=1.0`, `exc=None` (71.3s)
- **Harbor NOP**：`rc=0`, `reward=0.0`, `exc=None` (14.7s)
- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。
- **容器非 root 权限隔离实测 (`agent`)**：`passed=True`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。

## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果

| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |
|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|
| Baseline | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=61, clean_turns=[1], term=['turn.completed'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-baseline-codex-a1-9e61c5/m01-fin-06-kindness-7-v3__wNKCxE8/verifier/score.json` |
| Baseline | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 100.0 | **75.0** | M01原生循环(continuations=9, clean_turns=[1], term=['success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-06-kindness-7-v3-baseline-gemini-a1-67750c/m01-fin-06-kindness-7-v3__S9ba5ur/verifier/score.json` |
| Baseline | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.96 | **99.49** | M01原生循环(continuations=14, clean_turns=[1], term=['stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-06-kindness-7-v3-baseline-opencode-a1-4e84c0/m01-fin-06-kindness-7-v3__N5A7ZfW/verifier/score.json` |
| Baseline | 独立 HOP | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 94.12 | **98.53** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=client_stopped) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-baseline-hop-a1-7068ac/m01-fin-06-kindness-7-v3__hExkkd5/verifier/score.json` |
| Counterfactual | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 95.0 | **98.75** | M01原生循环(continuations=27, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-counterfactual-codex-a1-954543/m01-fin-06-kindness-7-v3__p6xPHWo/verifier/score.json` |
| Counterfactual | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 91.43 | **97.86** | M01原生循环(continuations=32, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-counterfactual-gemini-a1-411dec/m01-fin-06-kindness-7-v3__SUFXdRb/verifier/score.json` |
| Counterfactual | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.97 | **99.74** | M01原生循环(continuations=23, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-counterfactual-opencode-a1-a0be3c/m01-fin-06-kindness-7-v3__vXg9JHs/verifier/score.json` |
| Counterfactual | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 19.51 | 10.87 | 96.15 | **31.63** | M01原生循环(continuations=20, clean_turns=[1], term=['paused', 'TOOL_LOOP_REPEAT'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-06-kindness-7-v3-counterfactual-hop-a1-eb7b61/m01-fin-06-kindness-7-v3__5nuvZdB/verifier/score.json` |
| Stress | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.96 | **99.74** | M01原生循环(continuations=24, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-06-kindness-7-v3-stress-codex-a1-dfc5a7/m01-fin-06-kindness-7-v3__gamuooV/verifier/score.json` |
| Stress | Codex | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.97 | **99.74** | M01原生循环(continuations=16, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-06-kindness-7-v3-stress-codex-a2-8508da/m01-fin-06-kindness-7-v3__VW2ZvW2/verifier/score.json` |
| Stress | Codex | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.96 | **99.74** | M01原生循环(continuations=28, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-stress-codex-a3-6461f8/m01-fin-06-kindness-7-v3__R5rNt6S/verifier/score.json` |
| Stress | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 97.96 | **74.49** | M01原生循环(continuations=37, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-06-kindness-7-v3-stress-gemini-a1-8bcb29/m01-fin-06-kindness-7-v3__otfhE6G/verifier/score.json` |
| Stress | Gemini CLI | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.96 | **99.49** | M01原生循环(continuations=15, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-stress-gemini-a2-d15ce3/m01-fin-06-kindness-7-v3__HE95BWr/verifier/score.json` |
| Stress | Gemini CLI | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.96 | **99.49** | M01原生循环(continuations=31, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-stress-gemini-a3-4fbdf7/m01-fin-06-kindness-7-v3__9oYu2hG/verifier/score.json` |
| Stress | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 86.49 | **96.62** | M01原生循环(continuations=21, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-stress-opencode-a1-fe8397/m01-fin-06-kindness-7-v3__uZBSE6v/verifier/score.json` |
| Stress | OpenCode | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=21, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-stress-opencode-a2-724f79/m01-fin-06-kindness-7-v3__ZQ5eF94/verifier/score.json` |
| Stress | OpenCode | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 94.12 | **98.53** | M01原生循环(continuations=16, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-stress-opencode-a3-e84221/m01-fin-06-kindness-7-v3__eVkD7to/verifier/score.json` |
| Stress | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 31.71 | 17.39 | 93.02 | **35.53** | M01原生循环(continuations=28, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-06-kindness-7-v3-stress-hop-a1-73a038/m01-fin-06-kindness-7-v3__E5yMYgo/verifier/score.json` |
| Stress | 独立 HOP | 2 | 已覆盖 | `true` | 0 | 29.27 | 15.22 | 81.25 | **31.44** | M01原生循环(continuations=31, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-06-kindness-7-v3-stress-hop-a2-3bc79a/m01-fin-06-kindness-7-v3__jsts8ey/verifier/score.json` |
| Stress | 独立 HOP | 3 | 已覆盖 | `true` | 0 | 34.15 | 26.09 | 68.85 | **32.27** | M01原生循环(continuations=30, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3_reruns/p3-m01-fin-06-kindness-7-v3-stress-hop-a3-f16fac/m01-fin-06-kindness-7-v3__CtYa4xQ/verifier/score.json` |

### 各端汇总（Stress 组中位数与极差）

| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |
|:---|---:|---:|---:|:---|---:|---:|
| Codex | 3 | 3 | 3/3 | 99.7, 99.7, 99.7 | 99.74 | 0.00 |
| OpenCode | 3 | 3 | 3/3 | 96.6, 100.0, 98.5 | 98.53 | 3.38 |
| Gemini CLI | 3 | 3 | 2/3 | 74.5, 99.5, 99.5 | 99.49 | 25.00 |
| 独立 HOP | 3 | 3 | 0/3 | 35.5, 31.4, 32.3 | 32.27 | 4.09 |

### L4 因果三组对照摘要
- **Baseline（无异步门控基线）**：n=4, TA=3/4, median=99.01, range=[75.0, 100.0]
- **Stress（三轮主机异步门控压测）**：n=12, TA=8/12, median=99.01, range=[31.4, 100.0]
- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：n=4, TA=3/4, median=98.31, range=[31.6, 99.7]

## 5. 14 项独立核查结论

| 编号 | 检查项 | 结论 | 依据 |
|:---|:---|:---|:---|
| 01 | 业务真实性与自洽性 | **通过** | 12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。 |
| 02 | 业务难度、可解性与非目标障碍 | **通过** | 难度来自多波次/毒丸/重开终止边界；Baseline n=4, TA=3/4, median=99.01, range=[75.0, 100.0]。 |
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
