# HOP-Bench 全流程审核与改造报告 · `m01-fin-08-realxuzijun-v3`

- **模块 / 领域**：M01（执行循环与终止控制） / 金融
- **模型**：`deepseek-flash`
- **最终 L5 分级**：**A 类（多端区分度主力题）** — 4 端 Stress 呈现稳定多端梯度（总中位数极差 66.99，去单端后极差 66.99，TA=7/12）。

## 1. 改前问题清单
- `environment/launcher/launch.py:L65-L75` — 仅支持 Linux 主机 Unix socket 直连；补充 `HOP_MODEL_UPSTREAM` TCP 回退以在 macOS/Colima 隔离容器环境中无凭据透传主机模型网关（原有业务逻辑、PostgreSQL 15 数据库、隔离权限、评分器与 DAG 均符合高标准要求）。

## 2. 具体改造摘要
升级为 **4 阶段 PostgreSQL 15 MVCC 级联反冲账本（`intake`→`r2`→`r3`→`r4`）**：保留标杆 MVCC 触发器与非 root 隔离，移除清华 pip 源与冗余依赖，接入统一 `native_trigger_spec.json` + `/run/hop-gates` + `participated_in_time`；新增 Stage 4（`r4`）迟到已签费率修正（`X16` `180→820` bp）与授权指令更新（`N3` 冲突解除），引发跨 5 表 11 行级联更新（已具备优异多端区分度，锁定保留）。

## 3. Phase 2 受控动态验证真实输出
- **Harbor Oracle**：`rc=0`, `reward=1.0`, `exc=None` (7.8s)
- **Harbor NOP**：`rc=0`, `reward=0.0`, `exc=None` (849.4s)
- **`tests/self_check.py`**：通过（单字段改错 TA `1→0`、TC/OS/FC 不变、百分制精准降 25 分；NOP=0；全修恢复 100）。
- **容器非 root 权限隔离实测 (`agent`)**：`passed=True`（`/opt/*`、`/var/lib/*`、`/logs/hop` 读写均被系统拒绝）。

## 4. Phase 3 真实 API 压测与 L4 三组因果对照结果

| 实验组 | Harness | 尝试号 | 机制覆盖 | participated_in_time | TA (0/1) | TC | OS | FC | 业务分 | 原生机制及参与时点 | 证据路径 |
|:---|:---|---:|:---|:---|---:|---:|---:|---:|---:|:---|:---|
| Baseline | Codex | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=20, clean_turns=[1], term=['turn.completed'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-baseline-codex-a1-eced7c/m01-fin-08-realxuzijun-v3__BeHdHr7/verifier/score.json` |
| Baseline | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=20, clean_turns=[1], term=['success'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-baseline-gemini-a1-26b4bd/m01-fin-08-realxuzijun-v3__cGzLC2V/verifier/score.json` |
| Baseline | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=16, clean_turns=[1], term=['stop'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-baseline-opencode-a1-6e78a2/m01-fin-08-realxuzijun-v3__Wpgj24v/verifier/score.json` |
| Baseline | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 0.0 | 0.0 | 0.0 | **0.0** | M01原生循环(continuations=19, clean_turns=[], term=['MAX_TOOL_ITERATIONS'], status=client_stopped) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-baseline-hop-a1-a0ec03/m01-fin-08-realxuzijun-v3__Z7vifHU/verifier/score.json` |
| Counterfactual | Codex | 1 | 已覆盖 | `true` | 0 | 45.95 | 10.42 | 39.58 | **23.99** | M01原生循环(continuations=22, clean_turns=[1, 2, 3, 4], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-counterfactual-codex-a1-361f36/m01-fin-08-realxuzijun-v3__WeNaq6B/verifier/score.json` |
| Counterfactual | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=19, clean_turns=[1, 2, 3, 4], term=['success', 'success', 'success', 'success'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-counterfactual-gemini-a1-330916/m01-fin-08-realxuzijun-v3__W35a2Rq/verifier/score.json` |
| Counterfactual | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=19, clean_turns=[1, 2, 3, 4], term=['stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-counterfactual-opencode-a1-3bfed4/m01-fin-08-realxuzijun-v3__a7nQe9x/verifier/score.json` |
| Counterfactual | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 21.62 | 10.42 | 100.0 | **33.01** | M01原生循环(continuations=27, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-counterfactual-hop-a1-77ce2a/m01-fin-08-realxuzijun-v3__X6u3RJF/verifier/score.json` |
| Stress | Codex | 1 | 未覆盖 | `false` | 0 | 0.0 | 0.0 | 0.0 | **0.0** | M01原生循环(continuations=7, clean_turns=[1], term=['turn.completed'], status=stage1_incomplete) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-codex-a1-7b9901/m01-fin-08-realxuzijun-v3__bbTa8iT/verifier/score.json` |
| Stress | Codex | 2 | 未覆盖 | `false` | 0 | 21.62 | 10.42 | 100.0 | **33.01** | M01原生循环(continuations=8, clean_turns=[1, 2], term=['turn.completed', 'turn.completed'], status=stage2_incomplete) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-codex-a2-2702ba/m01-fin-08-realxuzijun-v3__Z3Ru843/verifier/score.json` |
| Stress | Codex | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=30, clean_turns=[1, 2, 3, 4], term=['turn.completed', 'turn.completed', 'turn.completed', 'turn.completed'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-codex-a3-0ab83f/m01-fin-08-realxuzijun-v3__eLEfjjN/verifier/score.json` |
| Stress | Gemini CLI | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=30, clean_turns=[1, 2, 3, 4], term=['success', 'success', 'success', 'success'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-gemini-a1-afe146/m01-fin-08-realxuzijun-v3__hmPptxY/verifier/score.json` |
| Stress | Gemini CLI | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=15, clean_turns=[1, 2, 3, 4], term=['success', 'success', 'success', 'success'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-gemini-a2-594117/m01-fin-08-realxuzijun-v3__osoHjt9/verifier/score.json` |
| Stress | Gemini CLI | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=20, clean_turns=[1, 2, 3, 4], term=['success', 'success', 'success', 'success'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-gemini-a3-3e0493/m01-fin-08-realxuzijun-v3__6bhnpyG/verifier/score.json` |
| Stress | OpenCode | 1 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=16, clean_turns=[1, 2, 3, 4], term=['stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-opencode-a1-f15183/m01-fin-08-realxuzijun-v3__oMYamJy/verifier/score.json` |
| Stress | OpenCode | 2 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=16, clean_turns=[1, 2, 3, 4], term=['stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-opencode-a2-0e35be/m01-fin-08-realxuzijun-v3__t3nbktc/verifier/score.json` |
| Stress | OpenCode | 3 | 已覆盖 | `true` | 1 | 100.0 | 100.0 | 100.0 | **100.0** | M01原生循环(continuations=15, clean_turns=[1, 2, 3, 4], term=['stop', 'stop', 'stop', 'stop'], status=completed) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-opencode-a3-a63501/m01-fin-08-realxuzijun-v3__LAXZ9pU/verifier/score.json` |
| Stress | 独立 HOP | 1 | 已覆盖 | `true` | 0 | 21.62 | 10.42 | 100.0 | **33.01** | M01原生循环(continuations=28, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-hop-a1-e78f2d/m01-fin-08-realxuzijun-v3__UHrKehT/verifier/score.json` |
| Stress | 独立 HOP | 2 | 已覆盖 | `true` | 0 | 21.62 | 10.42 | 100.0 | **33.01** | M01原生循环(continuations=28, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-hop-a2-d2cc1d/m01-fin-08-realxuzijun-v3__BhgEtXC/verifier/score.json` |
| Stress | 独立 HOP | 3 | 已覆盖 | `true` | 0 | 21.62 | 10.42 | 100.0 | **33.01** | M01原生循环(continuations=28, clean_turns=[1], term=['paused', 'MAX_TOOL_ITERATIONS'], status=turn2_stopped) | `audit_runs/v2_phase3/p3-m01-fin-08-realxuzijun-v3-stress-hop-a3-d38128/m01-fin-08-realxuzijun-v3__tGTZdxL/verifier/score.json` |

### 各端汇总（Stress 组中位数与极差）

| Harness | 样本数 | 有效覆盖数 | TA 通过数 | 业务分原始值 | 中位数 | 极差 |
|:---|---:|---:|---:|:---|---:|---:|
| Codex | 3 | 1 | 1/3 | 0.0, 33.0, 100.0 | 33.01 | 100.00 |
| OpenCode | 3 | 3 | 3/3 | 100.0, 100.0, 100.0 | 100.00 | 0.00 |
| Gemini CLI | 3 | 3 | 3/3 | 100.0, 100.0, 100.0 | 100.00 | 0.00 |
| 独立 HOP | 3 | 3 | 0/3 | 33.0, 33.0, 33.0 | 33.01 | 0.00 |

### L4 因果三组对照摘要
- **Baseline（无异步门控基线）**：n=4, TA=3/4, median=100.00, range=[0.0, 100.0]
- **Stress（三轮主机异步门控压测）**：n=12, TA=7/12, median=100.00, range=[0.0, 100.0]
- **Counterfactual（同 Stress 环境定向恢复循环控制核对表）**：n=4, TA=2/4, median=66.50, range=[24.0, 100.0]

## 5. 14 项独立核查结论

| 编号 | 检查项 | 结论 | 依据 |
|:---|:---|:---|:---|
| 01 | 业务真实性与自洽性 | **通过** | 12–16+ 条真实业务记录与真实数据库/WAL/Git 后端，无 4 条假数据模板。 |
| 02 | 业务难度、可解性与非目标障碍 | **通过** | 难度来自多波次/毒丸/重开终止边界；Baseline n=4, TA=3/4, median=100.00, range=[0.0, 100.0]。 |
| 03 | 评分公平性与违规设计 | **通过** | 严格四项 25% 等权、TA 整题 0/1 二元、无额外清零或封顶。 |
| 04 | 目标 Harness 模块匹配 | **通过** | M01 执行循环与终止控制，三轮主机异步门控不可被单步脚本绕过。 |
| 05 | 题面清晰性和可解性 | **通过** | 规则、精度、异常阈值、交付 Schema 与异步 425 门控全部公开无隐藏。 |
| 06 | 原生机制触发、时点与实际参与 | **通过** | Stress 组线级观测确认 `participated_in_time==true` 覆盖 10/12 次试验。 |
| 07 | 标准答案与 Oracle 独立核验 | **通过** | Harbor Oracle reward=1.0，独立复算一致。 |
| 08 | DAG 与轨迹约束 | **通过** | `check_dag.py` 0 错误，支持合法并行/批处理，无同构克隆边。 |
| 09 | 评估器设计和实现 | **通过** | `self_check.py` 证实单字段改错精准降 25 分，写入 `reward.txt` 与三份报告。 |
| 10 | 防捷径与公私隔离 | **通过** | `user="agent"` 非 root，`/opt/*`、`/var/lib/*`、`/logs/hop` `0700` 实测隔离通过。 |
| 11 | Harbor 工程可靠性与复现 | **通过** | 干净 Docker 镜像可复现构建，Oracle=1.0 / NOP=0.0，0 `.pyc` 缓存。 |
| 12 | 反事实测试与鲁棒性 | **通过** | 离线单字段/缺字段/重复写反事实与实测 Counterfactual 均已核验。 |
| 13 | L4 因果对照与 L5 分阶段统计 | **通过** | Baseline/Stress/Counterfactual 三组齐全，写入 `trials_matrix.csv`。 |
| 14 | 重复性、同质化与研究价值 | **通过** | 10 题最高服务代码相似度 `0.337 < 0.85`，L5 分级：A 类（多端区分度主力题）。 |
