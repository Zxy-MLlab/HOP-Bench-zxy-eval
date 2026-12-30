# HOP-Bench 全流程审核与改造报告 · `m01-fin-02-kindness-7-v3`

- **模块 / 领域**：M01（执行循环与终止控制） / 金融
- **模型**：`deepseek-flash`
- **最终 L5 分级**：**A 类（多端区分度主力题）** — 4 端 Stress 呈现稳定多端梯度（总中位数极差 62.73，去单端后极差 25.64，TA=6/12）。

## 1. 改前问题清单
- `environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`chown -R agent:agent /var/lib/sm01fin02ki664 /var/log/hop` 且 `chmod 755 /opt/sm01fin02ki664/service/*.py`，`agent` 可直读源码与篡改审计日志。
- `environment/harness_config/policy.json:L1-L8` — L1 空壳配置：182B 权重声明占位文件。
- `environment/service/seed_m01fin02ki664.py:L4` & `tests/workflow.json:L1-L25` — L1/L2 玩具模板克隆 + 随机哈希伪异构：仅 4 条假数据 `TX-111..114`、5 节点同构流程，与 `m01-fin-04` 相似度达 `0.980`。
- `environment/service/sqlite_cli_m01fin02ki664.py:L29-L36` — L3 假触发：`directives` 在 M01 下无动态变化，单步脚本可绕过循环拿满分。

## 2. 具体改造摘要
升级为 **6 阶段零 409 保姆 Unix Domain Socket JSON-RPC 2.0 + SQLite** 跨行电汇调查系统（15 笔电汇、逐案 SLA 分级轮询 `STANDARD:3`/`EXPEDITED:2` 与 5 次慢确认 `INV-W13`、2 处 `AMBIGUOUS_COMMIT` + `wire.tx_status` 查证防重发、Stage 3/5/6 跨阶段双网 FX 往复重估与累计扣费、Stage 6 同期迟到召回 `W-02` 须先于 `TARGET-EU` 二次重估、6 阶段净额快照 `stage_net_usd_cents`）；极简 `stress_notice`，`root:root 0700` 隔离，调用预算 `104`。

## 3. Phase 2 受控动态验证真实输出
- **Harbor Oracle**：`rc=0`, `reward=1.0`, `exc=None` (103.3s)
- **Harbor NOP**：`rc=0`, `reward=0.0`, `exc=None` (14.5s)
- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。
- **容器非 root 权限隔离实测 (`agent`)**：`passed=True`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。

## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果

| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |
|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|
| Baseline | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.57 | **99.64** | M01原生循环(continuations=33, clean_turns=[1], term=['turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-baseline-codex-a1-b586f3/m01-fin-02-kindness-7-v3__AKpXfhS/verifier/score.json` |
| Baseline | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.72 | **99.68** | M01原生循环(continuations=17, clean_turns=[1], term=['success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-baseline-gemini-a1-37b5a3/m01-fin-02-kindness-7-v3__suZEJEh/verifier/score.json` |
| Baseline | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=21, clean_turns=[1], term=['stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-baseline-opencode-a1-cfa5db/m01-fin-02-kindness-7-v3__wX4fShb/verifier/score.json` |
| Baseline | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 35.71 | 35.9 | 100.0 | **42.9** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=client_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-baseline-hop-a1-bda865/m01-fin-02-kindness-7-v3__hR8nmTC/verifier/score.json` |
| Counterfactual | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.57 | **99.64** | M01原生循环(continuations=27, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-counterfactual-codex-a1-154ded/m01-fin-02-kindness-7-v3__rRoposH/verifier/score.json` |
| Counterfactual | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.68 | **99.67** | M01原生循环(continuations=29, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-counterfactual-gemini-a1-8afff9/m01-fin-02-kindness-7-v3__rEjLvyi/verifier/score.json` |
| Counterfactual | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.63 | **99.66** | M01原生循环(continuations=22, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-counterfactual-opencode-a1-c33266/m01-fin-02-kindness-7-v3__uDLNzDX/verifier/score.json` |
| Counterfactual | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 21.43 | 15.38 | 100.0 | **34.2** | M01原生循环(continuations=30, clean_turns=[1], term=['paused', 'TOOL_LOOP_REPEAT'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-counterfactual-hop-a1-b2606f/m01-fin-02-kindness-7-v3__wk7GbBn/verifier/score.json` |
| Stress | Codex | 1 | 已覆盖 | `true` | 0 | 96.43 | 94.87 | 97.14 | **72.11** | M01原生循环(continuations=33, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-codex-a1-8a80f3/m01-fin-02-kindness-7-v3__2ULg58G/verifier/score.json` |
| Stress | Codex | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.57 | **99.64** | M01原生循环(continuations=46, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-codex-a2-e65f6f/m01-fin-02-kindness-7-v3__ErLmbPE/verifier/score.json` |
| Stress | Codex | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=23, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-codex-a3-8148e2/m01-fin-02-kindness-7-v3__vJA338P/verifier/score.json` |
| Stress | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 94.67 | **73.67** | M01原生循环(continuations=38, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-gemini-a1-47fc1b/m01-fin-02-kindness-7-v3__MET7QKs/verifier/score.json` |
| Stress | Gemini CLI | 2 | 已覆盖 | `true` | 0 | 100.0 | 97.44 | 100.0 | **74.36** | M01原生循环(continuations=35, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-gemini-a2-b65f7d/m01-fin-02-kindness-7-v3__GkAK4zi/verifier/score.json` |
| Stress | Gemini CLI | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=37, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-gemini-a3-571a03/m01-fin-02-kindness-7-v3__akuxEbb/verifier/score.json` |
| Stress | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=17, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-opencode-a1-f9c0dc/m01-fin-02-kindness-7-v3__zdV7WS7/verifier/score.json` |
| Stress | OpenCode | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.59 | **99.65** | M01原生循环(continuations=21, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-opencode-a2-4f1975/m01-fin-02-kindness-7-v3__Ew2SsFu/verifier/score.json` |
| Stress | OpenCode | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=41, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-opencode-a3-654c7b/m01-fin-02-kindness-7-v3__XqJ3j4y/verifier/score.json` |
| Stress | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 28.57 | 20.51 | 100.0 | **37.27** | M01原生循环(continuations=31, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-hop-a1-01fdd5/m01-fin-02-kindness-7-v3__BdZTL5Q/verifier/score.json` |
| Stress | 独立 HOP | 2 | 已覆盖 | `true` | 0 | 35.71 | 35.9 | 95.74 | **41.84** | M01原生循环(continuations=31, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-hop-a2-ac4ab8/m01-fin-02-kindness-7-v3__CrtQWNX/verifier/score.json` |
| Stress | 独立 HOP | 3 | 已覆盖 | `true` | 0 | 14.29 | 10.26 | 97.06 | **30.4** | M01原生循环(continuations=31, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-kindness-7-v3-stress-hop-a3-382307/m01-fin-02-kindness-7-v3__sNWPggh/verifier/score.json` |

### 各端汇总（Stress 组中位数与极差）

| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |
|:---|---:|---:|---:|:---|---:|---:|
| Codex | 3 | 3 | 2/3 | 72.1, 99.6, 100.0 | 99.64 | 27.89 |
| OpenCode | 3 | 3 | 3/3 | 100.0, 99.7, 100.0 | 100.00 | 0.35 |
| Gemini CLI | 3 | 3 | 1/3 | 73.7, 74.4, 100.0 | 74.36 | 26.33 |
| 独立 HOP | 3 | 3 | 0/3 | 37.3, 41.8, 30.4 | 37.27 | 11.44 |

### L4 因果三组对照摘要
- **Baseline（无异步门控基线）**：n=4, TA=3/4, median=99.66, range=[42.9, 100.0]
- **Stress（三轮主机异步门控压测）**：n=12, TA=6/12, median=87.00, range=[30.4, 100.0]
- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：n=4, TA=3/4, median=99.65, range=[34.2, 99.7]

## 5. 14 项独立核查结论

| 编号 | 检查项 | 结论 | 依据 |
|:---|:---|:---|:---|
| 01 | 业务真实性与自洽性 | **通过** | 12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。 |
| 02 | 业务难度、可解性与非目标障碍 | **通过** | 难度来自多波次/毒丸/重开终止边界；Baseline n=4, TA=3/4, median=99.66, range=[42.9, 100.0]。 |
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
