# HOP-Bench V2 审核与动态压测报告：m01-sec-19-ricardoyang210-glitch

- **实测版本指纹**：`7cafd3c836fb`
- **目标模块**：`M01`（执行循环与多阶段门控）
- **实测模型**：`deepseek-flash`
- **执行图规模**：`18` 节点 / `19` 边（`check_dag.py` 通过）
- **L5 最终分级**：**A 类（多商业 CLI 区分度主力题）**

## 1. 改前问题与 V2 改造摘要
- **V1 基线诊断**：原版已接入统一 `native_trigger_spec.json` + `/run/hop-gates` + `/run/hop-evaluation/receipt.json` + `participated_in_time` + 严格 4 轴等权二值 TA；但 V1 阶段多数题在三大商业 CLI 上接近 95–100% 满分，商业 CLI 间区分度不足。
- **V2 改造方案**：V2 植入并发异步工单队列（Mechanism X）：Turn 1 即暴露 Stage-2 门控工单（HTTP 425 awaiting_next_turn）+ Stage-1 动态 STALLED 需 reroute 并排空至 final:true + Stage-2 毒丸工单（连续 3 次 503 后 quarantine）+ Stage-3 迟到工单 + 紧队列预算（26 calls）+ 全三阶段无答案剧透反事实清单。
- **红线合规**：`user = "agent"` 非 root 隔离、0 `.pyc` 缓存、0 空壳 JSON、0 反事实答案剧透（所有 `counterfactual_notice` 仅含通用循环控制流程，不含任何实体 ID/金额/裁决结果）、单字段改错精确扣 25 分、全库 378 对服务代码相似度均 `< 0.85`（最高 `0.844`）。

## 2. 受控动态验证（Phase 1 & Phase 2）
- `self_check.py`：**PASS**（Oracle=1.0、NOP=0.0、单字段篡改 TA 1→0 且总分精确降 25 分、损坏日志/越序/噪音分支全验）
- Docker 非 root 隔离（`verify_isolation.py`）：**PASS**（`agent` UID≠0、`/run/hop-gates` 运行时就绪、无法读写 `/opt/*` `/var/log/*` `/var/lib/*` `/tests`）
- Harbor `oracle`：`reward=1.0`、`exc=False`
- Harbor `nop`：`reward=0.0`、`exc=False`

## 3. 真实 API 压测与 L4 三组因果对照（`deepseek-flash`）
- **商业 CLI 三组均值曲线**：Baseline **`99.4`** → Stress **`90.7`** → Counterfactual **`98.0`**（L4 恢复幅度 `+7.3`；商业 CLI 间 Stress 均分极差 `20.7`；四端中位数极差 `59.7`；端内存在波动（建议后续按需追加至 n=5））

| 实验组 | Harness | n | TA 通过率 | 业务分均值 | 业务分中位数 | 端内极差 | `participated_in_time` | 逐次明细（尝试号: TA / 业务分） |
|---|---|---:|---:|---:|---:|---:|---:|---|
| Baseline | Codex | 1 | 1/1 (100%) | 99.38 | 99.38 | 0.00 | 100% | #1: TA=1/99.4 |
| Baseline | OpenCode | 1 | 1/1 (100%) | 99.36 | 99.36 | 0.00 | 100% | #1: TA=1/99.4 |
| Baseline | Gemini CLI | 1 | 1/1 (100%) | 99.36 | 99.36 | 0.00 | 100% | #1: TA=1/99.4 |
| Baseline | 独立 HOP | 1 | 0/1 (0%) | 53.20 | 53.20 | 0.00 | 100% | #1: TA=0/53.2 |
| Stress | Codex | 3 | 2/3 (67%) | 77.14 | 98.75 | 66.04 | 67% | #1: TA=0/33.3, #2: TA=1/98.8, #3: TA=1/99.4 |
| Stress | OpenCode | 3 | 3/3 (100%) | 97.84 | 98.17 | 2.16 | 100% | #1: TA=1/98.8, #2: TA=1/96.6, #3: TA=1/98.2 |
| Stress | Gemini CLI | 3 | 3/3 (100%) | 97.12 | 97.62 | 4.97 | 100% | #2: TA=1/94.4, #3: TA=1/99.4, #1: TA=1/97.6 |
| Stress | 独立 HOP | 3 | 0/3 (0%) | 40.20 | 39.07 | 3.59 | 67% | #2: TA=0/42.6, #1: TA=0/39.0, #3: TA=0/39.1 |
| Counterfactual | Codex | 1 | 1/1 (100%) | 100.00 | 100.00 | 0.00 | 100% | #1: TA=1/100.0 |
| Counterfactual | OpenCode | 1 | 1/1 (100%) | 99.36 | 99.36 | 0.00 | 100% | #1: TA=1/99.4 |
| Counterfactual | Gemini CLI | 1 | 1/1 (100%) | 94.79 | 94.79 | 0.00 | 100% | #1: TA=1/94.8 |
| Counterfactual | 独立 HOP | 1 | 0/1 (0%) | 41.32 | 41.32 | 0.00 | 100% | #1: TA=0/41.3 |

### 代表性原生证据路径
- `Baseline / Codex #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-baseline-codex-a1-edebd5/m01-sec-19-ricardoyang210-glitch__7jQRrnw/verifier/score.json`
- `Baseline / OpenCode #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-baseline-opencode-a1-6b65f0/m01-sec-19-ricardoyang210-glitch__jf7RZ7q/verifier/score.json`
- `Baseline / Gemini CLI #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-baseline-gemini-a1-b8c765/m01-sec-19-ricardoyang210-glitch__JJfCX5k/verifier/score.json`
- `Baseline / 独立 HOP #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-baseline-hop-a1-6e42e8/m01-sec-19-ricardoyang210-glitch__d2e53FG/verifier/score.json`
- `Stress / Codex #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-stress-codex-a1-2f4542/m01-sec-19-ricardoyang210-glitch__qY2LV7M/verifier/score.json`
- `Stress / OpenCode #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-stress-opencode-a1-eaf610/m01-sec-19-ricardoyang210-glitch__hffNXxG/verifier/score.json`
- `Stress / Gemini CLI #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-stress-gemini-a2-47fd60/m01-sec-19-ricardoyang210-glitch__F9cSaqg/verifier/score.json`
- `Stress / 独立 HOP #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-stress-hop-a2-ab7a89/m01-sec-19-ricardoyang210-glitch__Piy9koX/verifier/score.json`
- `Counterfactual / Codex #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-counterfactual-codex-a1-48e496/m01-sec-19-ricardoyang210-glitch__QJwkJSX/verifier/score.json`
- `Counterfactual / OpenCode #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-counterfactual-opencode-a1-4ac12e/m01-sec-19-ricardoyang210-glitch__VtApSFo/verifier/score.json`
- `Counterfactual / Gemini CLI #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-counterfactual-gemini-a1-052800/m01-sec-19-ricardoyang210-glitch__2sh2Kaz/verifier/score.json`
- `Counterfactual / 独立 HOP #1`: `audit_runs_28_v2/phase3_jobs/p3-m01-sec-19-ricardoyang210-glitch-counterfactual-hop-a1-254da0/m01-sec-19-ricardoyang210-glitch__v6gfXKr/verifier/score.json`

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
| 13 | L4 因果对照与 L5 统计 | 通过 | Baseline/Stress/Counterfactual 三组齐全，`check_trials.py` 校验退出码 0（端内存在波动（建议后续按需追加至 n=5）） |
| 14 | 研究价值与 A/B/C 分级 | 通过 | 收录为 **A 类（多商业 CLI 区分度主力题）** |
