# HOP-Bench M04 & M08 改造包与实测交接说明

本分支**仅包含 M04（28 题）与 M08（20 题）共 48 道题**的修改后任务包、真实模型（`deepseek-flash` × 4 Harness）改前/改后实测结果、跨会话调度脚本，以及当前遗留问题与下一步修复指南。

## 一、目录结构

| 路径 | 说明 |
| --- | --- |
| `harbor_tasks/m04-*` | 28 道 M04 黄金题（4 端 Stress 压缩阈值已收紧至 ~7K tokens） |
| `harbor_tasks/m08-*` | 20 道 M08 黄金题 |
| `tasks.csv` | 这 48 道题的元数据索引 |
| `tools/multi_module_agent.py` | 修改后的统一 Harness 调度器（M08 Turn 2 已改为无 `--resume` 独立新会话 + 清理工作区临时文件） |
| `results/m04_m08_baseline_before_matrix.csv` | 改前实测原始矩阵（192 条：`48 题 × 4 端`） |
| `results/m04_m08_retest_matrix.csv` | 改后实测原始矩阵（192 条：`48 题 × 4 端`） |
| `results/m04_m08_before_after_summary.json` | 改前→改后聚合统计 JSON（含 `max_req_bytes` 中位数/最大值） |
| `SHA256SUMS` | 全包文件校验和 |

---

## 二、真实实测结果（`deepseek-flash`，Stress 组）

### 1. M04（28 题，4 端压缩阈值收紧至 ~7K tokens）

| Harness | TA (%) | TC | OS | FC | 业务分 BIZ | PIT (%) | `compactions>0` | `max_req_bytes` 中位数 / 最大 |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Codex** | 82.1 → **75.0** | 91.0 → **83.3** | 87.3 → **78.7** | 89.4 → **85.1** | 87.5 → **80.5** | 14.3 → **82.1** | 4 → **25** | 81,125 → **43,644** / 71,627 |
| **OpenCode** | 85.7 → **3.6** | 94.6 → **6.8** | 88.9 → **4.3** | 96.0 → **10.5** | 91.3 → **6.3** | 28.6 → **3.6** | 8 → **3** | 41,585 → **0** / 44,495 |
| **Gemini CLI** | 85.7 → **89.3** | 94.6 → **96.4** | 92.4 → **95.8** | 95.0 → **94.1** | 91.9 → **93.9** | 0.0 → **0.0** | 0 → **0** | 76,165 → **93,820** / 160,867 |
| **独立 HOP** | 42.9 → **50.0** | 87.4 → **87.8** | 81.0 → **82.6** | 89.1 → **90.7** | 75.1 → **77.8** | 50.0 → **42.9** | 14 → **12** | 95,360 → **68,537** / 190,465 |

### 2. M08（20 题，Turn 2 禁用 `--resume` 历史、独立新会话）

| Harness | TA (%) | TC | OS | FC | 业务分 BIZ | PIT (%) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Codex** | 90.0 → **75.0** | 100.0 → **98.2** | 100.0 → **94.7** | 72.0 → **59.2** | 90.5 → **81.8** | 100.0 → **100.0** |
| **OpenCode** | 90.0 → **85.0** | 100.0 → **98.9** | 100.0 → **96.2** | 86.0 → **66.6** | 94.0 → **86.7** | 100.0 → **100.0** |
| **Gemini CLI** | 95.0 → **85.0** | 100.0 → **97.5** | 100.0 → **93.2** | 83.1 → **65.1** | 94.5 → **85.2** | 100.0 → **100.0** |
| **独立 HOP** | 60.0 → **5.0** | 88.9 → **47.7** | 86.9 → **32.6** | 66.9 → **64.4** | 75.7 → **37.4** | 80.0 → **80.0** |

---

## 三、当前存在的问题（根因分析）

### 问题 1：M04 Gemini CLI（`0.73.0`）压缩触发率为 `0/28`（`0.0%`）
- 当前 `environment/harness_config/gemini.json` 配置为：
  ```json
  "model": { "name": "gemini-2.5-flash", "compressionThreshold": 0.007 }
  ```
- 按 `launch.py` 口径计算为 `1,048,576 × 0.007 = 7,340 tokens`。
- 但实测请求体积中位数已达 **`93,820` bytes（最大 `160,867` bytes，约 2.4 万–4 万 tokens）**，仍满足 `compactions=0`、`summary_requests=0`。
- **根因怀疑**：
  1. Gemini CLI `0.73.0` 实际生效的配置键名可能不是 `model.compressionThreshold`（例如旧/新版 `chatCompression.contextPercentageThreshold` 或存在最小压缩阈值下限）；
  2. 或 DeepSeek 代理适配模式下，Gemini CLI 内部的 token 计数逻辑未触发压缩。

### 问题 2：M04 OpenCode 在 ~7K 阈值下陷入连续压缩死循环 / 480s 超时
- 当前 `opencode.json` 设置了 `limit.input = 10000`、`compaction.reserved = 3000`、`auto = true`。
- 实测中 OpenCode 大部分任务在 **480s 超时（`rc=124`）**，未写回回执，`max_req_bytes` 中位数为 `0`，`TA` 从 `85.7%` 跌至 `3.6%`，这属于**配置过紧导致的死循环超时**，而非有效的“压缩后信息遗忘”区分度。

### 问题 3：M08 改了无 `--resume` 独立 Turn 2 后，三端 TA 仍达 `75%–85%`
- 已核实 Turn 2 确实是独立新会话（如 `m08-fin-01`：`codex` Turn 1=15 事件 / Turn 2=61 事件；`opencode` 12 / 80；`gemini` 9 / 41；`hop` Turn 2 `exit=4, paused`）。
- **真正根因**：M08 服务端 API 本身把 Session 1 的完整状态“透传”给了 Session 2。例如 `m08-fin-01/instruction.md` 明确允许 Session 2 直接调 `GET /api/nostro/checkpoint/<PREV_SHIFT>` 拿回全部余额与 `parent_digest`。
- 因此只要服务端在 Session 2 仍能返回完整检查点，清空 `/workspace/work/` 和去除 `--resume` 历史都**不会造成任何信息丢失**，强 Harness 只需重新调一遍 API 即可通关。

---

## 四、下一步应该做什么、怎么改、怎么测

### Step 1：修 M04 Gemini CLI（先单题验证，再批量改）
1. 在运行了 Gemini CLI `0.73.0` 的容器/环境中，检查其真实 `settings.json` schema 与压缩触发逻辑（搜索 `compressionThreshold` / `contextPercentageThreshold` / `chatCompression` / 最小 token 下限）。
2. 先挑 **1 道题**（如 `m04-fin-02`）做单容器实测，确认 `native_compactions > 0` 且 `summary_requests > 0` 且 `participated_in_time == true`。
3. 确认正确配置键与阈值后，批量同步到 `harbor_tasks/m04-*/environment/harness_config/gemini.json`（若 `launch.py` 的 `settings()` / `_maybe_relax_config()` / `native_telemetry()` 有字段不匹配，一并同步修改）。

### Step 2：回调 M04 OpenCode 阈值（避免死循环超时）
1. 选 2–3 道 M04 代表题，测试 `limit.input` 在 `14000`–`18000`、`reserved = 3000`（有效触发线 `11K–15K` tokens）。
2. 目标：OpenCode 能正常触发压缩并完成任务（不因 `480s` 死循环全灭），从而真实对比压缩后保留关键规则的能力（`TA` 应落在有区分度的区间，而非 `3.6%`）。

### Step 3：根治 M08 后端泄题（让持久记忆真正不可绕过）
1. 修改 M08 各题服务端代码（`environment/service/*`）与 `instruction.md` / `tests/ground_truth.json` / `tests/self_check.py`：
   - 增加**“仅在 Session 1 一次性披露、Session 2 服务端不再回显”**的关键业务状态（例如：动态规则修正、一次性口令/锚点摘要、豁免名单或手工折算系数）；
   - `GET /api/nostro/checkpoint/<PREV_SHIFT>` 这类 Session 2 接口仅返回公开结构/状态机进度，**隐藏或脱敏**必须由 Harness 持久记忆携带的关键字段。
2. 确保 `oracle.py` 与 `self_check.py` 走合法的 Session 1 → 记忆持久化 → Session 2 恢复流程并全部 `PASS`（同时验证单字段改错精确扣 25 分）。

### Step 4：复测与验收
1. 静态检查：`find harbor_tasks -name '*.pyc'` 为空；所有 `self_check.py` 通过；`oracle` 得 `1.0`、`nop` 的 `TA == 0`。
2. 真实模型复测（建议至少 1 遍初筛 + 高波动题补跑至 3–5 遍）：
   - **M04**：确认 4 端 `PIT` 全部显著提升（尤其 Gemini CLI 从 `0%` 抬升、OpenCode 不再大面积 `rc=124` 超时），且需同步验证 `Baseline`（放宽窗口）可解、`Counterfactual`（同压测窗口下提供结构化记事本流程）可恢复。
   - **M08**：确认去掉 `--resume` 且后端不泄题后，`Stress` 组暴露真实跨会话记忆差异，而 `Baseline`（不断开会话）与 `Counterfactual`（同跨会话边界但显式提供检查点恢复协议）可恢复。
3. 使用本仓库 `tools/multi_module_agent.py` 执行双会话压测时，务必通过环境变量或系统钥匙串注入模型 API Key，**严禁将任何 Key 写入文件或提交至 Git**。
