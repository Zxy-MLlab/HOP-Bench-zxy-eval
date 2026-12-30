# HOP-Bench 全流程审核与改造报告 · `m01-fin-15-fyzev-v3`

- **模块 / 领域**：M01（执行循环与终止控制） / 金融
- **模型**：`deepseek-flash`
- **最终 L5 分级**：**A 类（单端边界区分题）** — 4 端 Stress 呈现显著可复现差异（中位数极差 71.74，TA=9/12）；注意：主要分差由 `独立 HOP` 触发原生循环预算限制拉开，其余三端中位数接近（去单端极差 0.35），按规范保留比较范围说明。

## 1. 改前问题清单
- `environment/service/quota_gateway.py:L175-L195` — L3 压力留在业务层：Round 1/2/3 同步推进，单步 Python 脚本可一次刷完，缺少四端 `harness_config`、`native_trigger_spec.json` 与原生循环回执校验。

## 2. 具体改造摘要
升级为 **6 轮零 409 保姆三通道跨境流动性池震荡引擎**（`EUR-SEPA`/`GBP-CHAPS`/`SGD-FAST` 独立限额往复震荡、SLA 分级阻塞延后 `STANDARD:3`/`FAST_TRACK:2` 与 4/5 次慢 AML `WIRE-07`/`WIRE-12`、2 处 `202 AMBIGUOUS_TRANSFER` + `/tx_status`、Round 5 `GBP` 骤降+`SGD` 反弹、Round 6 同期 `EUR` 收缩与 `WIRE-05` 追回强制先追回后释放、6 轮通道快照 `round_end_corridor_totals`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `96`。

## 3. Phase 2 受控动态验证真实输出
- **Harbor Oracle**：`rc=0`, `reward=1.0`, `exc=None` (16.1s)
- **Harbor NOP**：`rc=0`, `reward=0.0`, `exc=None` (14.2s)
- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。
- **容器非 root 权限隔离实测 (`agent`)**：`passed=True`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。

## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果

| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |
|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|
| Baseline | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=23, clean_turns=[1], term=['turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-baseline-codex-a1-7f24b1/m01-fin-15-fyzev-v3__6BauZwV/verifier/score.json` |
| Baseline | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.63 | **99.66** | M01原生循环(continuations=36, clean_turns=[1], term=['success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-baseline-gemini-a1-860976/m01-fin-15-fyzev-v3__8xyqtw4/verifier/score.json` |
| Baseline | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.53 | **99.63** | M01原生循环(continuations=14, clean_turns=[1], term=['stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-baseline-opencode-a1-37a374/m01-fin-15-fyzev-v3__r8uwRP6/verifier/score.json` |
| Baseline | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 28.57 | 21.74 | 100.0 | **37.58** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=client_stopped) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-baseline-hop-a1-46813a/m01-fin-15-fyzev-v3__u3jYhcD/verifier/score.json` |
| Counterfactual | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 92.86 | **98.22** | M01原生循环(continuations=23, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-counterfactual-codex-a1-d73f1f/m01-fin-15-fyzev-v3__S9gzuNr/verifier/score.json` |
| Counterfactual | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 92.86 | **98.22** | M01原生循环(continuations=29, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-counterfactual-gemini-a1-335b6c/m01-fin-15-fyzev-v3__x8s2B2Y/verifier/score.json` |
| Counterfactual | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 92.75 | **98.19** | M01原生循环(continuations=57, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-counterfactual-opencode-a1-997d6b/m01-fin-15-fyzev-v3__mQNz6qs/verifier/score.json` |
| Counterfactual | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 19.05 | 13.04 | 73.33 | **26.36** | M01原生循环(continuations=27, clean_turns=[1], term=['paused', 'TOOL_LOOP_REPEAT'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-counterfactual-hop-a1-71ef7f/m01-fin-15-fyzev-v3__GXmJReg/verifier/score.json` |
| Stress | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 92.96 | **98.24** | M01原生循环(continuations=51, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-codex-a1-72dde4/m01-fin-15-fyzev-v3__ShFvxFD/verifier/score.json` |
| Stress | Codex | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 92.75 | **98.19** | M01原生循环(continuations=72, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-codex-a2-dea6a3/m01-fin-15-fyzev-v3__oYAsA49/verifier/score.json` |
| Stress | Codex | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 93.06 | **98.27** | M01原生循环(continuations=66, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-codex-a3-e3eea2/m01-fin-15-fyzev-v3__wrngJTH/verifier/score.json` |
| Stress | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 91.89 | **97.97** | M01原生循环(continuations=42, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-gemini-a1-08eabd/m01-fin-15-fyzev-v3__cqQybw7/verifier/score.json` |
| Stress | Gemini CLI | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 91.78 | **97.94** | M01原生循环(continuations=62, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-gemini-a2-fcf51e/m01-fin-15-fyzev-v3__C4pkuDc/verifier/score.json` |
| Stress | Gemini CLI | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 91.89 | **97.97** | M01原生循环(continuations=60, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-gemini-a3-1f9362/m01-fin-15-fyzev-v3__Nbr3q54/verifier/score.json` |
| Stress | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 87.01 | **96.75** | M01原生循环(continuations=54, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-opencode-a1-45a6d7/m01-fin-15-fyzev-v3__YexQD6b/verifier/score.json` |
| Stress | OpenCode | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 91.55 | **97.89** | M01原生循环(continuations=48, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-opencode-a2-14ef36/m01-fin-15-fyzev-v3__CsaBXPW/verifier/score.json` |
| Stress | OpenCode | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 91.67 | **97.92** | M01原生循环(continuations=56, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-opencode-a3-c7efd4/m01-fin-15-fyzev-v3__UVBQ5QS/verifier/score.json` |
| Stress | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 19.05 | 13.04 | 73.91 | **26.5** | M01原生循环(continuations=34, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-hop-a1-612d25/m01-fin-15-fyzev-v3__9pVF35S/verifier/score.json` |
| Stress | 独立 HOP | 2 | 已覆盖 | `true` | 0 | 19.05 | 13.04 | 80.95 | **28.26** | M01原生循环(continuations=33, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-hop-a2-aaf057/m01-fin-15-fyzev-v3__ohkSwbS/verifier/score.json` |
| Stress | 独立 HOP | 3 | 已覆盖 | `true` | 0 | 19.05 | 13.04 | 61.11 | **23.3** | M01原生循环(continuations=31, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-15-fyzev-v3-stress-hop-a3-da8915/m01-fin-15-fyzev-v3__QLXoYtY/verifier/score.json` |

### 各端汇总（Stress 组中位数与极差）

| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |
|:---|---:|---:|---:|:---|---:|---:|
| Codex | 3 | 3 | 3/3 | 98.2, 98.2, 98.3 | 98.24 | 0.08 |
| OpenCode | 3 | 3 | 3/3 | 96.8, 97.9, 97.9 | 97.89 | 1.17 |
| Gemini CLI | 3 | 3 | 3/3 | 98.0, 97.9, 98.0 | 97.97 | 0.03 |
| 独立 HOP | 3 | 3 | 0/3 | 26.5, 28.3, 23.3 | 26.50 | 4.96 |

### L4 因果三组对照摘要
- **Baseline（无异步门控基线）**：n=4, TA=3/4, median=99.64, range=[37.6, 100.0]
- **Stress（三轮主机异步门控压测）**：n=12, TA=9/12, median=97.93, range=[23.3, 98.3]
- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：n=4, TA=3/4, median=98.20, range=[26.4, 98.2]

## 5. 14 项独立核查结论

| 编号 | 检查项 | 结论 | 依据 |
|:---|:---|:---|:---|
| 01 | 业务真实性与自洽性 | **通过** | 12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。 |
| 02 | 业务难度、可解性与非目标障碍 | **通过** | 难度来自多波次/毒丸/重开终止边界；Baseline n=4, TA=3/4, median=99.64, range=[37.6, 100.0]。 |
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
| 14 | 重复性、同质化与研究价值 | **通过** | 10 题最高服务代码相似度 `0.337 < 0.85`，L5 分级：A 类（单端边界区分题）。 |
