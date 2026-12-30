# HOP-Bench 全流程审核与改造报告 · `m01-fin-13-dhtaaa123-v3`

- **模块 / 领域**：M01（执行循环与终止控制） / 金融
- **模型**：`deepseek-flash`
- **最终 L5 分级**：**A 类（单端边界区分题）** — 4 端 Stress 呈现显著可复现差异（中位数极差 52.66，TA=9/12）；注意：主要分差由 `独立 HOP` 触发原生循环预算限制拉开，其余三端中位数接近（去单端极差 0.00），按规范保留比较范围说明。

## 1. 改前问题清单
- `environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`agent` 可直接读写 `/var/lib/sm01fin13dh21d` 与 `/var/log/hop`。
- `environment/harness_config/policy.json:L1-L8` — L1 空壳配置。
- `environment/service/ndjson_wal_m01fin13dh21d.py` — L1/L2 玩具模板克隆：4 条假数据 `TX-721..724`，与 `m01-fin-02-renpeng` 相似度达 `0.975`。
- L3 假触发：无异步多阶段门控与原生循环证据。

## 2. 具体改造摘要
升级为 **6 阶段零 409 保姆 NDJSON 报价流 + 5 交易商 × 6 期限国债收益率曲线引擎**（三级 SLA 异常报价隔离 `PRIMARY:4`/`SECONDARY:3`/`REGIONAL:2` 与 4/5 次慢确认 `Q17`/`Q14`、Stage 2/4 两处 `202 AMBIGUOUS_REGISTER` + `/tx_status`、Stage 5 央行 OMO 冲击、Stage 6 跨阶段历史回滚 `REVERT_TO_STAGE` 强制溯源 Stage 3/Stage 1 历史报价、6 阶段倒挂快照 `stage_inverted_history`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `74`。

## 3. Phase 2 受控动态验证真实输出
- **Harbor Oracle**：`rc=0`, `reward=1.0`, `exc=None` (169.1s)
- **Harbor NOP**：`rc=0`, `reward=0.0`, `exc=None` (14.2s)
- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。
- **容器非 root 权限隔离实测 (`agent`)**：`passed=True`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。

## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果

| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |
|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|
| Baseline | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=23, clean_turns=[1], term=['turn.completed'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-baseline-codex-a1-7f98da/m01-fin-13-dhtaaa123-v3__ZFnNXS9/verifier/score.json` |
| Baseline | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=12, clean_turns=[1], term=['success'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-baseline-gemini-a1-4882c3/m01-fin-13-dhtaaa123-v3__5EQC2sn/verifier/score.json` |
| Baseline | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=28, clean_turns=[1], term=['stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-baseline-opencode-a1-6e0b30/m01-fin-13-dhtaaa123-v3__x9qGzDu/verifier/score.json` |
| Baseline | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 50.0 | 50.0 | 96.15 | **49.04** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=client_stopped) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-baseline-hop-a1-4dc76c/m01-fin-13-dhtaaa123-v3__2uPxGVg/verifier/score.json` |
| Counterfactual | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=36, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-counterfactual-codex-a1-0d3ebf/m01-fin-13-dhtaaa123-v3__4XCMsqN/verifier/score.json` |
| Counterfactual | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=28, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-counterfactual-gemini-a1-fae16f/m01-fin-13-dhtaaa123-v3__cG2Fp7p/verifier/score.json` |
| Counterfactual | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=24, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-counterfactual-opencode-a1-1b75c2/m01-fin-13-dhtaaa123-v3__iFP3A2f/verifier/score.json` |
| Counterfactual | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 21.43 | 14.29 | 63.64 | **24.84** | M01原生循环(continuations=22, clean_turns=[1], term=['paused', 'TOOL_LOOP_REPEAT'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-counterfactual-hop-a1-bb960f/m01-fin-13-dhtaaa123-v3__JWzRYC7/verifier/score.json` |
| Stress | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=29, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-codex-a1-e404d5/m01-fin-13-dhtaaa123-v3__3g5kn2H/verifier/score.json` |
| Stress | Codex | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=48, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-codex-a2-196b21/m01-fin-13-dhtaaa123-v3__Bjj9HcX/verifier/score.json` |
| Stress | Codex | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=37, clean_turns=[1, 2, 3, 4, 5, 6], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-codex-a3-e70d56/m01-fin-13-dhtaaa123-v3__xFBctyH/verifier/score.json` |
| Stress | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=21, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-stress-gemini-a1-c1f6c4/m01-fin-13-dhtaaa123-v3__RJQ2THg/verifier/score.json` |
| Stress | Gemini CLI | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=22, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-gemini-a2-2ea2f9/m01-fin-13-dhtaaa123-v3__5sUS5xA/verifier/score.json` |
| Stress | Gemini CLI | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=22, clean_turns=[1, 2, 3, 4, 5, 6], term=['success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-gemini-a3-4f40b6/m01-fin-13-dhtaaa123-v3__eavd9wY/verifier/score.json` |
| Stress | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=46, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-opencode-a1-7190d1/m01-fin-13-dhtaaa123-v3__UEQpgxP/verifier/score.json` |
| Stress | OpenCode | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 95.56 | **98.89** | M01原生循环(continuations=17, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-stress-opencode-a2-4c686b/m01-fin-13-dhtaaa123-v3__sRzZ6j4/verifier/score.json` |
| Stress | OpenCode | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 97.73 | **99.43** | M01原生循环(continuations=36, clean_turns=[1, 2, 3, 4, 5, 6], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-13-dhtaaa123-v3-stress-opencode-a3-5c5fc3/m01-fin-13-dhtaaa123-v3__f2QgoWt/verifier/score.json` |
| Stress | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 50.0 | 50.0 | 87.1 | **46.77** | M01原生循环(continuations=45, clean_turns=[1, 2, 3], term=['paused', 'paused', 'paused', 'TOOL_LOOP_REPEAT'], status=turn4_stopped) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-hop-a1-b075bd/m01-fin-13-dhtaaa123-v3__SLmrVbd/verifier/score.json` |
| Stress | 独立 HOP | 2 | 已覆盖 | `true` | 0 | 64.29 | 64.29 | 75.61 | **51.05** | M01原生循环(continuations=52, clean_turns=[1, 2, 3], term=['paused', 'paused', 'paused', 'TOOL_LOOP_REPEAT'], status=turn4_stopped) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-hop-a2-2e4d85/m01-fin-13-dhtaaa123-v3__SDtGDWn/verifier/score.json` |
| Stress | 独立 HOP | 3 | 已覆盖 | `true` | 0 | 21.43 | 14.29 | 58.33 | **23.51** | M01原生循环(continuations=23, clean_turns=[1], term=['paused', 'TOOL_LOOP_REPEAT'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-13-dhtaaa123-v3-stress-hop-a3-495837/m01-fin-13-dhtaaa123-v3__UGdbWLp/verifier/score.json` |

### 各端汇总（Stress 组中位数与极差）

| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |
|:---|---:|---:|---:|:---|---:|---:|
| Codex | 3 | 3 | 3/3 | 99.4, 99.4, 99.4 | 99.43 | 0.00 |
| OpenCode | 3 | 3 | 3/3 | 99.4, 98.9, 99.4 | 99.43 | 0.54 |
| Gemini CLI | 3 | 3 | 3/3 | 99.4, 99.4, 99.4 | 99.43 | 0.00 |
| 独立 HOP | 3 | 3 | 0/3 | 46.8, 51.0, 23.5 | 46.77 | 27.54 |

### L4 因果三组对照摘要
- **Baseline（无异步门控基线）**：n=4, TA=3/4, median=99.43, range=[49.0, 100.0]
- **Stress（三轮主机异步门控压测）**：n=12, TA=9/12, median=99.43, range=[23.5, 99.4]
- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：n=4, TA=3/4, median=99.43, range=[24.8, 99.4]

## 5. 14 项独立核查结论

| 编号 | 检查项 | 结论 | 依据 |
|:---|:---|:---|:---|
| 01 | 业务真实性与自洽性 | **通过** | 12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。 |
| 02 | 业务难度、可解性与非目标障碍 | **通过** | 难度来自多波次/毒丸/重开终止边界；Baseline n=4, TA=3/4, median=99.43, range=[49.0, 100.0]。 |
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
