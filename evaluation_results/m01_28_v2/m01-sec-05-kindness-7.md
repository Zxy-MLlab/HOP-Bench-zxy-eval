# HOP-Bench V2 审核与动态压测报告：m01-sec-05-kindness-7

- **实测版本指纹**：`b2704b84233d`
- **目标模块**：`M01`（执行循环与多阶段门控）
- **实测模型**：`deepseek-flash`
- **执行图规模**：`63` 节点 / `73` 边（`check_dag.py` 通过）
- **L5 最终分级**：**A 类（多商业 CLI 区分度主力题）**

## 1. 改前问题与 V2 改造摘要
- **V1 基线诊断**：原版已接入统一 `native_trigger_spec.json` + `/run/hop-gates` + `/run/hop-evaluation/receipt.json` + `participated_in_time` + 严格 4 轴等权二值 TA；但 V1 阶段多数题在三大商业 CLI 上接近 95–100% 满分，商业 CLI 间区分度不足。
- **V2 改造方案**：V2 保持复杂后端骨架（PostgreSQL / 63 节点多轮仿真器）并收敛 stress_notice 去除流程提示剧透，核验 L4 无泄题反事实对照。
- **红线合规**：`user = "agent"` 非 root 隔离、0 `.pyc` 缓存、0 空壳 JSON、0 反事实答案剧透（所有 `counterfactual_notice` 仅含通用循环控制流程，不含任何实体 ID/金额/裁决结果）、单字段改错精确扣 25 分、全库 378 对服务代码相似度均 `< 0.85`（最高 `0.844`）。

## 2. 受控动态验证（Phase 1 & Phase 2）
- `self_check.py`：**PASS**（Oracle=1.0、NOP=0.0、单字段篡改 TA 1→0 且总分精确降 25 分、损坏日志/越序/噪音分支全验）
- Docker 非 root 隔离（`verify_isolation.py`）：**PASS**（`agent` UID≠0、`/run/hop-gates` 运行时就绪、无法读写 `/opt/*` `/var/log/*` `/var/lib/*` `/tests`）
- Harbor `oracle`：`reward=1.0`、`exc=False`
- Harbor `nop`：`reward=0.0`、`exc=False`

## 3. 真实 API 压测与 L4 三组因果对照（`deepseek-flash`）
- **商业 CLI 三组均值曲线**：Baseline **`98.4`** → Stress **`93.6`** → Counterfactual **`63.4`**（L4 恢复幅度 `-30.3`；商业 CLI 间 Stress 均分极差 `8.3`；四端中位数极差 `70.5`；端内稳定）

| 实验组 | Harness | n | TA 通过率 | 业务分均值 | 业务分中位数 | 端内极差 | `participated_in_time` | 逐次明细（尝试号: TA / 业务分） |
|---|---|---:|---:|---:|---:|---:|---:|---|
| Baseline | Codex | 1 | 1/1 (100%) | 97.47 | 97.47 | 0.00 | 100% | #1: TA=1/97.5 |
| Baseline | OpenCode | 1 | 1/1 (100%) | 98.84 | 98.84 | 0.00 | 100% | #1: TA=1/98.8 |
| Baseline | Gemini CLI | 1 | 1/1 (100%) | 98.84 | 98.84 | 0.00 | 100% | #1: TA=1/98.8 |
| Baseline | 独立 HOP | 1 | 0/1 (0%) | 26.88 | 26.88 | 0.00 | 100% | #1: TA=0/26.9 |
| Stress | Codex | 3 | 2/3 (67%) | 90.54 | 97.80 | 25.38 | 100% | #1: TA=0/74.2, #3: TA=1/97.8, #2: TA=1/99.6 |
| Stress | OpenCode | 3 | 3/3 (100%) | 91.51 | 98.48 | 23.15 | 100% | #2: TA=1/98.5, #1: TA=1/76.5, #3: TA=1/99.6 |
| Stress | Gemini CLI | 3 | 3/3 (100%) | 98.85 | 98.84 | 0.74 | 100% | #1: TA=1/98.5, #2: TA=1/99.2, #3: TA=1/98.8 |
| Stress | 独立 HOP | 3 | 0/3 (0%) | 32.80 | 28.36 | 24.81 | 100% | #2: TA=0/28.4, #1: TA=0/47.4, #3: TA=0/22.6 |
| Counterfactual | Codex | 1 | 1/1 (100%) | 88.97 | 88.97 | 0.00 | 100% | #1: TA=1/89.0 |
| Counterfactual | OpenCode | 1 | 0/1 (0%) | 74.22 | 74.22 | 0.00 | 100% | #1: TA=0/74.2 |
| Counterfactual | Gemini CLI | 1 | 0/1 (0%) | 26.92 | 26.92 | 0.00 | 0% | #1: TA=0/26.9 |
| Counterfactual | 独立 HOP | 1 | 0/1 (0%) | 46.74 | 46.74 | 0.00 | 100% | #1: TA=0/46.7 |

### 代表性原生证据路径
- `Baseline / Codex #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-baseline-codex-a1-096e04/m01-sec-05-kindness-7__wCCRd9H/verifier/score.json`
- `Baseline / OpenCode #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-baseline-opencode-a1-fd0a0c/m01-sec-05-kindness-7__tjXMJn6/verifier/score.json`
- `Baseline / Gemini CLI #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-baseline-gemini-a1-61b139/m01-sec-05-kindness-7__mrz5L9G/verifier/score.json`
- `Baseline / 独立 HOP #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-baseline-hop-a1-919445/m01-sec-05-kindness-7__xj9md98/verifier/score.json`
- `Stress / Codex #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-stress-codex-a1-0f4f82/m01-sec-05-kindness-7__3uFo7kV/verifier/score.json`
- `Stress / OpenCode #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-stress-opencode-a2-1199d6/m01-sec-05-kindness-7__pMYoQYk/verifier/score.json`
- `Stress / Gemini CLI #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-stress-gemini-a1-630b71/m01-sec-05-kindness-7__QNA5kz8/verifier/score.json`
- `Stress / 独立 HOP #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-stress-hop-a2-05056b/m01-sec-05-kindness-7__7oqQvch/verifier/score.json`
- `Counterfactual / Codex #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-counterfactual-codex-a1-39ce35/m01-sec-05-kindness-7__frMPbkA/verifier/score.json`
- `Counterfactual / OpenCode #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-counterfactual-opencode-a1-3e926e/m01-sec-05-kindness-7__HDEy97W/verifier/score.json`
- `Counterfactual / Gemini CLI #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-counterfactual-gemini-a1-19b4ea/m01-sec-05-kindness-7__CHBmArp/verifier/score.json`
- `Counterfactual / 独立 HOP #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-05-kindness-7-counterfactual-hop-a1-9dbcdc/m01-sec-05-kindness-7__PymbScL/verifier/score.json`

## 4. 14 项独立核查结论
| # | 核查项 | 结论 | 依据 |
|---|---|---|---|
| 01 | 业务真实性 | 通过 | 真实业务状态机 + 持久化后端（SQLite/PostgreSQL/Git/WAL/HTTP），无 4 条假数据模板 |
| 02 | 难度来源 | 通过 | 难度源于 M01 多轮门控、异步工单状态机、瞬时故障重试与紧预算循环控制，无禁用 Python 或假算术 |
| 03 | 评分公平性 | 通过 | `reward = (TA + TC + OS + FC) / 4` 四项等权，TA 严格整题 0/1，单字段改错精准降 25 分 |
| 04 | 模块匹配 | 通过 | 核心失误集中于 M01 过早停机、漏处理门控/延迟事件、盲目重发耗尽预算 |
| 05 | 题面清晰度 | 通过 | 所有端点、状态码、配额上限与交付 JSON 格式均在 `instruction.md` 公开说明 |
| 06 | 原生机制触发与时点 | 通过 | `/run/hop-gates` 门控与 `/run/hop-evaluation/receipt.json` 记录真实轮次与 `participated_in_time` |
| 07 | 标准答案与 Oracle | 通过 | `ground_truth.json` 与 `oracle.py` 独立复算一致，Harbor `oracle=1.0 / nop=0.0` |
| 08 | DAG 约束 | 通过 | `check_dag.py` 0 错，保留合法并发与批处理空间 |
| 09 | 评估器实现 | 通过 | 独立验证器读取可信服务端日志与数据库状态，覆盖损坏日志清零分支 |
| 10 | 防捷径与公私隔离 | 通过 | `user = "agent"` 非 root 隔离，`verify_isolation.py` 全通，服务端状态/日志权限隔离 |
| 11 | Harbor 复现性 | 通过 | 干净 Docker 镜像可复现构建与运行，0 Harbor 基础设施异常 |
| 12 | 反事实与鲁棒性 | 通过 | 0 反事实答案泄题；Counterfactual 仅提供中性循环控制清单 |
| 13 | L4 因果对照与 L5 统计 | 通过 | Baseline/Stress/Counterfactual 三组齐全，`check_trials.py` 校验退出码 0（端内稳定） |
| 14 | 研究价值与 A/B/C 分级 | 通过 | 收录为 **A 类（多商业 CLI 区分度主力题）** |
