# HOP-Bench 异机接续执行指南（`v0.2 → v0.3` 白盒加压至 35%–65%）

> **本分支**：`Zxy-MLlab/HOP-Bench-zxy-eval @ handoff/v0.2-to-v0.3-runner`  
> **基准基线**：`m01-m03-m06-0.2`（`ce32651d`，81 道已全面去换皮、防绕过、Harbor 验通的 M01/M03/M06 任务）  
> **本包已内置**：全部 81 题 `harbor_tasks/`、6 端评测调度器 `audit_tools/`、防绕过规范 `audit_reports/DESIGN_PATTERNS_ANTI_BYPASS.md`、81×6 实测总表 `EVALUATION_81x6_STRESS.csv`、评测报告 `EVALUATION_REPORT_0.2.md`，以及 `hop-bench-task-refactor` Skill（`.agents/skills/hop-bench-task-refactor/`）。

---

## 一、当前已完成状态（v0.2）

1. **81 / 81 题工程与去换皮全绿**：
   - 覆盖 7 类真实后端（`sqlite+http` / `sqlite+unix_sock` / `sqlite+cli_ipc` / `sqlite+http+event_queue` / `http+wal_ndjson` / `http+git_repo` / `postgres+sql`），同模块服务端 AST 两两最高相似度：**M01=`0.0731`、M03=`0.0598`、M06=`0.0807`**（0 组换皮簇）。
   - 81 / 81 通过 `tests/self_check.py` 与 Harbor `oracle=1.000 / nop=0.000`，统一二值 `TA (0/1)` + 四轴等权 `(TA+TC+OS+FC)/4`（未舍入、单字段改错精确扣 25 分）。
2. **81 题 × 6 端 = 486 次真机 Stress 压测已全部跑通**：
   - 全库原生机制触发率（PIT）达到 **98.15%（477/486）**，彻底解决旧版单脚本 `try/except` 绕过问题。
   - **现状均分（底层模型统一为 `deepseek-flash`）**：
     - `Claude Code (2.1.358)`: TA **96.30%**（M01 90.9%, M03 100%, M06 100%）
     - `DSH (0.4.0-rc.2)`: TA **93.83%**（M01 93.9%, M03 96.0%, M06 91.3%, M06 FC 81.3%）
     - `Gemini CLI (0.73.0)`: TA **92.59%**（M01 93.9%, M03 88.0%, M06 95.7%）
     - `OpenCode (1.19.6)`: TA **91.36%**（M01 84.9%, M03 96.0%, M06 95.7%）
     - `Codex (0.177.4)`: TA **90.12%**（M01 87.9%, M03 92.0%, M06 91.3%, M06 FC 84.6%）
     - `独立 HOP (0.21.0)`: TA **6.17%**（M01 0.0%, M03 12.0%, M06 8.7%）
3. **当前核心缺口（下一阶段 v0.3 的唯一主目标）**：
   - 前 5 大 Harness 的整体 TA 仍停留在 **90%–96%**，尚未压到用户目标区间 **35%–65%**（目前仅有 19/81 题击穿 >=1 家 Top-5，其中 5 题 TA `<= 50%`：`m01-fin-17-kindness-7` 16.7%、`m06-med-10-dhtaaa123` 16.7%、`m01-fin-07-fyzev` 33.3%、`m03-fin-09-dhtaaa123` 50.0%、`m03-med-08-fyzev` 50.0%）。
   - **根因已定位**：
     1. 多数题目的 `instruction.md` 写了过细的步骤处方（“1. 查什么，2. 遇 503 先 rollback 再重试…”），把 `Stress` 组做成了半个 `Counterfactual` 组；
     2. 压测点偏重业务状态机，尚未针对开源 Harness 源码（Codex / OpenCode / Gemini CLI / DSH）的真实实现弱点做白盒加压；
     3. v0.2 采用单轮铺开，缺少“Stress 实测 → 5/5 全过则返工加压”的闭环。

---

## 二、新电脑一键环境恢复清单

> 支持 macOS (Apple Silicon / Intel) 或 Linux。注意：容器内为 Linux 架构（ARM64 Mac 用 `linux-arm64`，x86_64 机器对应替换为 `linux-x64`）。

1. **Docker & Harbor CLI**：
   - 启动 Docker（macOS 推荐 Colima / Docker Desktop）；
   - 安装 Harbor CLI（`pip install harbor` 或 `uv tool install harbor`）并确认 `harbor --help` 可用。
2. **配置 DeepSeek API Key**（切勿写入任何代码文件或 Git）：
   ```bash
   export DEEPSEEK_API_KEY="sk-..."
   # 若在 macOS 上可存入 Keychain 以便脚本读取：
   # security add-generic-password -a "$USER" -s hop-deepseek-api -w "sk-..."
   ```
3. **安装 6 个精确版本的 Harness 运行时**（放到 `~/.local/hop-tools` 与 `~/.local/hop-runtime-linux-arm64`，路径以 `audit_tools/run_m01_phase3.py` / `audit_tools/run_non_m01_phase3.py` 为准）：
   - `Codex`: `0.177.4`（Linux 二进制 -> `~/.local/hop-runtime-linux-arm64/codex`）
   - `OpenCode`: `1.19.6`（Linux 二进制 -> `~/.local/hop-runtime-linux-arm64/opencode`）
   - `Gemini CLI`: `@google/gemini-cli@0.73.0`（装入 `~/.local/hop-tools`）
   - `DSH`: `@deepseek-ai/dsh@0.4.0-rc.2` + Linux Node `v24.24.0`（`~/.local/hop-runtime-linux-arm64/node24`）+ 对应架构原生 addon（`node-addon-require-builtin-linux-*`、`@deepseek-ai/node-addon-system-linux-*`）
   - `Claude Code`: `@anthropic-ai/claude-code-linux-arm64@2.1.358`（ELF -> `~/.local/hop-runtime-linux-arm64/claude`）
   - `独立 HOP`: `@hoplogic/hopjit@0.21.0`（装入 `~/.local/hop-tools`）
4. **（白盒分析必备）克隆 4 个开源 Harness 精确对应版本源码到工作区外（如 `~/harness_src/`）**：
   - `Codex`: `rust-v0.177.4` (`50c90d2`)
   - `OpenCode`: `v1.19.6` (`f4e363c`)
   - `Gemini CLI`: `v0.73.0`
   - `DSH`: `dsh-v0.4.0-rc.2` (`29eacede`)

---

## 三、标准 6 端实测命令

```bash
# M01 任务 6 端 Stress / Baseline / Counterfactual 实测
python3 audit_tools/run_m01_phase3.py \
  --tasks-dir harbor_tasks \
  --tasks <task_id_1> <task_id_2> \
  --groups Stress \
  --harnesses codex opencode gemini dsh claude hop \
  --repeats 1 --workers 2 \
  --jobs-root audit_runs/v03_pilot \
  --csv audit_reports/v03_pilot_m01.csv

# M03 / M06 任务 6 端 Stress / Baseline / Counterfactual 实测
python3 audit_tools/run_non_m01_phase3.py \
  --tasks-dir harbor_tasks \
  --tasks <task_id_1> <task_id_2> \
  --groups Stress \
  --harnesses codex opencode gemini dsh claude hop \
  --repeats 1 --workers 2 \
  --jobs-root audit_runs/v03_pilot \
  --csv audit_reports/v03_pilot_non_m01.csv
```

> 并发注意：本地 Docker 同时跑 `--workers 2`（最多 2 路并发 = 4 容器），定期执行 `docker network prune -f` 防止子网池耗尽。

---

## 四、下一阶段（v0.3）执行路线：先 6 题白盒校准，达标再铺开

1. **Step 1（源码白盒挖掘 + 低分样本拆解）**：
   - 对比 `Codex 0.177.4` / `OpenCode 1.19.6` / `Gemini CLI 0.73.0` / `DSH 0.4.0-rc.2` 源码中的工具执行循环、输出截断阈值（stdout/stderr 截断与合并）、权限策略钩子、并行工具调用与错误重试实现；
   - 结合 v0.2 已打穿 Top-5 的 5 道标杆题（`m01-fin-17-kindness-7`、`m01-fin-07-fyzev`、`m03-fin-09-dhtaaa123`、`m03-med-08-fyzev`、`m06-med-10-dhtaaa123`），提炼各模块真正打中 Harness 机制边界的压测模式。
2. **Step 2（6 题校准试点：M01 / M03 / M06 各 2 题）**：
   - **剥离 `instruction.md` 中的步骤处方**（Stress 只给目标、规则与 CLI 文档，恢复流程清单严格移入 `Counterfactual`）；
   - 注入基于源码弱点的多样化原生机制压力点（禁止只抓一个弱点反复套壳）；
   - 实跑 6 端 **Stress + Baseline**，**必须形成“测出偏高 → 读 trace 归因 → 加压返工 → 重测”闭环**，直到这 6 题满足：
     - 前 5 大 Harness 平均 Stress TA 落在 **35%–65%**（且各 Harness 之间呈现明显分化）；
     - Baseline 平均 TA **`>= 85%`**（证明非隐藏规则/算术作假）；
     - `participated_in_time >= 95%`，Harbor `oracle=1.0 / nop=0.0`，AST 两两相似度 `< 0.45`。
3. **Step 3（批量铺开与最终发布 `m01-m03-m06-0.3`）**：
   - 6 题校准经用户确认后，按单题并发子代理模式将验证过的多样化加压模式推广至其余 75 题；
   - 最终更新全库 `SHA256SUMS`、推送 `m01-m03-m06-0.3`，并输出升级版《6 大 Agent Harness 原生模块评测与优化建议报告》。

---

## 五、不可违反的红线

- **绝不作假压分**：禁止隐藏规则、禁止无意义复杂算术、禁止禁用 Python/Shell、禁止强迫撞 423 误罚主动清锁。
- **评分铁律**：二值 `TA ∈ {0, 1}` 与 `TC/OS/FC` 完全独立、未舍入 `reward = (TA + TC + OS + FC) / 4.0`、单字段改错精确 `-25pt`、顶层 `_HOP_SELF_PATH = __file__`、真读 `/run/hop-evaluation/receipt.json`。
- **安全卫生**：0 `.pyc`/`__pycache__`、0 语法错、0 API Key 或本机绝对路径入库。
