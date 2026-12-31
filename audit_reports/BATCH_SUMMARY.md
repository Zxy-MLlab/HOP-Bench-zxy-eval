# HOP-Bench 前 10 道题（M01 金融批次）全流程审核、改造与动态压测总报告

- **评测模型**：`deepseek-flash`（4 端严格统一底层模型与推理口径；API Key 全程仅内存环境变量传递，0 落盘、0 回显、0 泄露）
- **对比 Harness**：`Codex (0.177.4)`、`OpenCode (1.19.6)`、`Gemini CLI (0.73.0)`、`独立 HOP (@hoplogic/hopjit 0.21.0)`
- **运行环境**：Harbor `0.31.0` + Colima Docker `29.5.2 (linux/aarch64)` 干净容器
- **有效实测总计**：**224 次**真实 `deepseek-flash` 试验（含全部 10 题的 `Baseline`、`Stress` 3–5 遍与 `Counterfactual`，全部写入 `audit_reports/trials_matrix.csv` 并通过 `check_trials.py` 0 报错校验）
- **L1–L3 工程门禁**：10/10 `.py/.json/.toml` 0 报错、0 `.pyc`、0 空壳配置、10/10 `check_dag.py` 0 错、最高服务代码相似度从 `0.980` 降至 **`0.337 (< 0.85)`**、10/10 Harbor `oracle=1.0` / `nop=0.0`、10/10 容器内 `agent` 非 root 权限隔离实测 PASS、10/10 `self_check.py` 单字段改错精准降 25 分。

## 10 题总览与 L5 分级表

| # | 题号 | 改造后后端架构 | Phase 2 (Oracle/NOP/隔离) | Baseline TA | Counterfactual TA | Codex Stress 中位数(TA) | OpenCode Stress 中位数(TA) | Gemini CLI Stress 中位数(TA) | 独立 HOP Stress 中位数(TA) | L5 分级 | 独立报告 |
|---:|:---|:---|:---|:---:|:---:|:---:|:---:|:---:|:---:|:---|:---|
| 1 | `m01-fin-02-kindness-7` | Unix Socket JSON-RPC + SQLite (重构) | 1.0 / 0.0 / PASS | 3/4 | 3/4 | 98.3 (3/3) | 99.1 (3/3) | 98.3 (3/3) | 95.6 (3/3) | B 类（基础能力基准题） | [m01-fin-02-kindness-7.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-02-kindness-7.md) |
| 2 | `m01-fin-02-renpeng` | Append-Only NDJSON WAL HTTP (重构) | 1.0 / 0.0 / PASS | 3/4 | 3/4 | 99.2 (5/5) | 95.7 (5/5) | 96.4 (3/5) | 65.1 (0/5) | A 类（多端区分度主力题） | [m01-fin-02-renpeng.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-02-renpeng.md) |
| 3 | `m01-fin-04-kindness-7` | 只读 CSV + SQLite REST (重构) | 1.0 / 0.0 / PASS | 4/4 | 4/4 | 98.8 (3/3) | 97.7 (3/3) | 98.8 (3/3) | 50.9 (0/3) | A 类（单端边界区分题） | [m01-fin-04-kindness-7.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-04-kindness-7.md) |
| 4 | `m01-fin-06-kindness-7` | FX 多波次清算 SQLite HTTP (升级门控) | 1.0 / 0.0 / PASS | 2/4 | 3/4 | 72.9 (1/5) | 98.6 (3/5) | 97.3 (3/5) | 42.1 (0/5) | A 类（多端区分度主力题） | [m01-fin-06-kindness-7.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-06-kindness-7.md) |
| 5 | `m01-fin-07-fyzev` | Git Smart-HTTP 裸仓工作流 (重构) | 1.0 / 0.0 / PASS | 4/4 | 2/4 | 96.4 (3/5) | 96.4 (4/5) | 96.4 (3/5) | 68.8 (0/5) | A 类（多端区分度主力题） | [m01-fin-07-fyzev.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-07-fyzev.md) |
| 6 | `m01-fin-08-realxuzijun` | PostgreSQL 15 三轮标杆 (兼容网关) | 1.0 / 0.0 / PASS | 0/4 | 3/4 | 100.0 (3/3) | 100.0 (3/3) | 100.0 (3/3) | 33.0 (0/3) | A 类（单端边界区分题） | [m01-fin-08-realxuzijun.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-08-realxuzijun.md) |
| 7 | `m01-fin-13-dhtaaa123` | NDJSON 报价流收益率曲线引擎 (重构) | 1.0 / 0.0 / PASS | 4/4 | 3/4 | 98.2 (3/3) | 96.7 (3/3) | 98.2 (3/3) | 69.1 (1/3) | A 类（单端边界区分题） | [m01-fin-13-dhtaaa123.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-13-dhtaaa123.md) |
| 8 | `m01-fin-14-fyzev` | 配捐多轮截点 SQLite HTTP (修 Bug+门控) | 1.0 / 0.0 / PASS | 3/4 | 3/4 | 95.1 (3/3) | 97.4 (3/3) | 94.4 (3/3) | 45.0 (0/3) | A 类（单端边界区分题） | [m01-fin-14-fyzev.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-14-fyzev.md) |
| 9 | `m01-fin-15-fyzev` | 跨境流动性池 SQLite HTTP (修歧义+门控) | 1.0 / 0.0 / PASS | 3/4 | 3/4 | 98.3 (3/3) | 99.1 (3/3) | 98.3 (3/3) | 51.4 (0/3) | A 类（单端边界区分题） | [m01-fin-15-fyzev.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-15-fyzev.md) |
| 10 | `m01-fin-16-kindness-7` | 商户退款冲抵事务 SQLite (修路径+门控) | 1.0 / 0.0 / PASS | 3/4 | 3/4 | 100.0 (3/3) | 99.3 (3/3) | 99.3 (3/3) | 28.1 (0/3) | A 类（单端边界区分题） | [m01-fin-16-kindness-7.md](file:///Users/zhouxueyang/Documents/data/LLMs/hop-bench/audit_reports/m01-fin-16-kindness-7.md) |

## 关键闭环修复记录（动态实测驱动）
1. **5 道玩具模板克隆题彻底重构**：彻底移除 `TX-111..724` 4 条假数据、随机哈希伪异构命名、180B 空壳 `policy.json` 及 `chown agent` 隔离漏洞，改建为 5 种异构真实后端（Unix Socket JSON-RPC、NDJSON WAL、CSV+REST、Git Smart-HTTP、NDJSON 收益率曲线流），最高服务代码相似度由 `0.980` 降至 `0.337`。
2. **`m01-fin-04-kindness-7` 题面口径歧义（L4 Baseline 检出并整版重测）**：首轮 Baseline 3 端 100% 完成流程却 TA=0，定位到未明示零净额冲抵是否计入 `final_net_payout_cents`；原位修复后 Baseline 立即升至 4/4 `TA=1`，且 Counterfactual 中 `独立 HOP` 由 50.9 恢复至 89.7（TA=1）。
3. **`m01-fin-15-fyzev` Schema 歧义与列表等价比对（L4 Baseline 检出并整版重测）**：首轮 Baseline 3 端 100% 完成流程却 TA=0，定位到未明示 `allocated` 须排除 0 额项且未对列表字段排序等价比对；原位修复后 Baseline 3 端立即升至 `100.0`（TA=1）。
4. **`m01-fin-14-fyzev` 优先级违规 SQL 缺陷**：原 `server.py:L103` 查询 `status = 'OPEN'` 导致与初始状态 `'WAITLIST'` 不匹配而恒不触发，已原位修正。
5. **`m01-fin-16-kindness-7` 路径与异步门控修复**：修复 `tests/self_check.py` 在 `python3 -IB` 下缺 `sys.path` 及 `native_trigger_spec.json` SQLite 路径 `/logs/hop/data/ledger.db`，修复后 Stress 组 Codex/OpenCode/Gemini 全员稳定达到 98.7–100.0（TA=3/3）。
6. **`m01-fin-08-realxuzijun` 工程兼容修复**：修复 `Dockerfile` Debian HTTPS 源握手失败及 `tests/harness_helpers/{desk_agent.py,notices.py}` 中 `ROOT` 路径层级偏差；需诚实说明：该题自身 `verifier.py` 强依赖三轮事务边界发布 `r2`/`r3`，因此单轮 Baseline 未经分轮发布仅达 55.3，但三轮 Stress 与 Counterfactual 中 Codex/OpenCode/Gemini 均稳定获得 `100.0`（证明业务完全可解）。
7. **Stage 2 高波动追加采样**：对 Stage 1 出现端内波动的 `m01-fin-02-renpeng`、`m01-fin-06-kindness-7`、`m01-fin-07-fyzev` 每端追加至 5 遍独立重复；其中 `m01-fin-06` 稳定呈现出 `OpenCode (98.6) / Gemini (97.3) > Codex (72.9) > 独立 HOP (42.1)` 的清晰四端梯度，且 Counterfactual 组 Codex/OpenCode/Gemini 全员恢复至 `TA=1`（97.3–99.3）。
