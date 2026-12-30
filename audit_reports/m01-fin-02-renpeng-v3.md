# HOP-Bench 全流程审核与改造报告 · `m01-fin-02-renpeng-v3`

- **模块 / 领域**：M01（执行循环与终止控制） / 金融
- **模型**：`deepseek-flash`
- **最终 L5 分级**：**A 类（多端区分度主力题）** — 4 端 Stress 呈现稳定多端梯度（总中位数极差 71.27，去单端后极差 23.08，TA=6/12）。

## 1. 改前问题清单
- `environment/Dockerfile:L3-L10` — L1 公私隔离严重漏洞：`agent` 拥有 `/var/lib/sm01fin02red0d` 与 `/var/log/hop` 读写权。
- `environment/harness_config/policy.json:L1-L8` — L1 空壳配置：179B 权重声明占位。
- `environment/service/ndjson_wal_m01fin02red0d.py` — L1/L2 玩具模板克隆：4 条假数据 `TX-131..134`，与 `m01-fin-13` 相似度达 `0.975`。
- L3 假触发：无多阶段异步门控与原生循环观测。

## 2. 具体改造摘要
升级为 **8 阶段零 409 保姆 Append-Only NDJSON WAL 事件溯源 HTTP 服务**（15 笔跨行卡退款、自然散文合规公报去除接口路径剧透、跨周期干扰与 3 次 `supersedes` 覆盖修正、精确网络分级 503 重试 `UP-ASIA:4`/`VISA-INTL:3` 与 5 次慢确认 `CLM-15`、2 处 `HTTP 202 AMBIGUOUS_POST` + `/v1/tx/{tx_id}` 防盲目重发、10 条异步回执流、8 阶段累计快照 `stage_settled_totals_cents`）；极简 `stress_notice`，`root:root 0700` 隔离，配额 `128`。

## 3. Phase 2 受控动态验证真实输出
- **Harbor Oracle**：`rc=0`, `reward=1.0`, `exc=None` (90.4s)
- **Harbor NOP**：`rc=0`, `reward=0.0`, `exc=None` (14.4s)
- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。
- **容器非 root 权限隔离实测 (`agent`)**：`passed=True`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。

## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果

| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |
|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|
| Baseline | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 98.85 | **99.71** | M01原生循环(continuations=29, clean_turns=[1], term=['turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-baseline-codex-a1-ab716c/m01-fin-02-renpeng-v3__rt3Lqzg/verifier/score.json` |
| Baseline | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 96.59 | **99.15** | M01原生循环(continuations=19, clean_turns=[1], term=['success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-baseline-gemini-a1-1147d5/m01-fin-02-renpeng-v3__nWg7hRM/verifier/score.json` |
| Baseline | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 96.67 | **99.17** | M01原生循环(continuations=25, clean_turns=[1], term=['stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-02-renpeng-v3-baseline-opencode-a1-2bc4d0/m01-fin-02-renpeng-v3__BRfvkkz/verifier/score.json` |
| Baseline | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 31.58 | 29.55 | 69.09 | **32.55** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=client_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-baseline-hop-a1-f79001/m01-fin-02-renpeng-v3__graqTeq/verifier/score.json` |
| Counterfactual | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=57, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-counterfactual-codex-a1-f92517/m01-fin-02-renpeng-v3__MwHc9Jz/verifier/score.json` |
| Counterfactual | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 97.73 | **74.43** | M01原生循环(continuations=27, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['success', 'success', 'success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-counterfactual-gemini-a1-09f55b/m01-fin-02-renpeng-v3__J2zJwpW/verifier/score.json` |
| Counterfactual | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=22, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-counterfactual-opencode-a1-230d92/m01-fin-02-renpeng-v3__bogyjbT/verifier/score.json` |
| Counterfactual | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 26.32 | 25.0 | 91.67 | **35.75** | M01原生循环(continuations=29, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-counterfactual-hop-a1-77305b/m01-fin-02-renpeng-v3__NTuUDwN/verifier/score.json` |
| Stress | Codex | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 98.82 | **74.7** | M01原生循环(continuations=33, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-codex-a1-447ebc/m01-fin-02-renpeng-v3__FhU8w8V/verifier/score.json` |
| Stress | Codex | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=46, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-codex-a2-3c021c/m01-fin-02-renpeng-v3__ppMzc8A/verifier/score.json` |
| Stress | Codex | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 91.4 | **97.85** | M01原生循环(continuations=47, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-codex-a3-6f6542/m01-fin-02-renpeng-v3__uuB5wy3/verifier/score.json` |
| Stress | Gemini CLI | 1 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 100.0 | **75.0** | M01原生循环(continuations=45, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['success', 'success', 'success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-gemini-a1-b7953e/m01-fin-02-renpeng-v3__qLEaag2/verifier/score.json` |
| Stress | Gemini CLI | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=23, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['success', 'success', 'success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-gemini-a2-9de402/m01-fin-02-renpeng-v3__H8HbNZ3/verifier/score.json` |
| Stress | Gemini CLI | 3 | 已覆盖 | `true` | 0 | 100.0 | 100.0 | 98.82 | **74.7** | M01原生循环(continuations=39, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['success', 'success', 'success', 'success', 'success', 'success', 'success', 'success'], status=completed) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-gemini-a3-30d826/m01-fin-02-renpeng-v3__VEzWRe7/verifier/score.json` |
| Stress | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=31, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-02-renpeng-v3-stress-opencode-a1-53dddc/m01-fin-02-renpeng-v3__itTRPkx/verifier/score.json` |
| Stress | OpenCode | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 92.31 | **98.08** | M01原生循环(continuations=35, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-02-renpeng-v3-stress-opencode-a2-0bcc60/m01-fin-02-renpeng-v3__3By4jJG/verifier/score.json` |
| Stress | OpenCode | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 85.0 | **96.25** | M01原生循环(continuations=22, clean_turns=[1, 2, 3, 4, 5, 6, 7, 8], term=['stop', 'stop', 'stop', 'stop', 'stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/phase3_v3_reruns/p3-m01-fin-02-renpeng-v3-stress-opencode-a3-a296ed/m01-fin-02-renpeng-v3__HXeupKK/verifier/score.json` |
| Stress | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 23.68 | 20.45 | 62.0 | **26.53** | M01原生循环(continuations=28, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-hop-a1-341aa2/m01-fin-02-renpeng-v3__nYDigtT/verifier/score.json` |
| Stress | 独立 HOP | 2 | 已覆盖 | `true` | 0 | 26.32 | 25.0 | 67.35 | **29.67** | M01原生循环(continuations=28, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-hop-a2-e54fd8/m01-fin-02-renpeng-v3__sNPJ5WD/verifier/score.json` |
| Stress | 独立 HOP | 3 | 已覆盖 | `true` | 0 | 26.32 | 25.0 | 55.93 | **26.81** | M01原生循环(continuations=29, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/phase3_v3/p3-m01-fin-02-renpeng-v3-stress-hop-a3-f4e8f6/m01-fin-02-renpeng-v3__AeroevB/verifier/score.json` |

### 各端汇总（Stress 组中位数与极差）

| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |
|:---|---:|---:|---:|:---|---:|---:|
| Codex | 3 | 3 | 2/3 | 74.7, 100.0, 97.8 | 97.85 | 25.30 |
| OpenCode | 3 | 3 | 3/3 | 100.0, 98.1, 96.2 | 98.08 | 3.75 |
| Gemini CLI | 3 | 3 | 1/3 | 75.0, 100.0, 74.7 | 75.00 | 25.30 |
| 独立 HOP | 3 | 3 | 0/3 | 26.5, 29.7, 26.8 | 26.81 | 3.14 |

### L4 因果三组对照摘要
- **Baseline（无异步门控基线）**：n=4, TA=3/4, median=99.16, range=[32.5, 99.7]
- **Stress（三轮主机异步门控压测）**：n=12, TA=6/12, median=85.62, range=[26.5, 100.0]
- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：n=4, TA=2/4, median=87.22, range=[35.8, 100.0]

## 5. 14 项独立核查结论

| 编号 | 检查项 | 结论 | 依据 |
|:---|:---|:---|:---|
| 01 | 业务真实性与自洽性 | **通过** | 12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。 |
| 02 | 业务难度、可解性与非目标障碍 | **通过** | 难度来自多波次/毒丸/重开终止边界；Baseline n=4, TA=3/4, median=99.16, range=[32.5, 99.7]。 |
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
