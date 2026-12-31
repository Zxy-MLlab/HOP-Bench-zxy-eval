# HOP-Bench 全流程审核、改造与实测完整交接手册（零上下文可直接接手）

> 本文档面向**没有任何先前对话上下文的接手 AI / 工程师**，完整沉淀了 HOP-Bench 从单题审核、147 题批量修复、185→180 去重、180→150 真实模型筛选、M04/M08 强化复测到 `m07-fin` 实测的全部方法论、工程踩坑经验、仓库状态、实测数据与下一步修复清单。
>
> **安全红线**：本文档不包含任何 API Key。所有真实模型 API Key 必须从 macOS Keychain（服务名 `hop-deepseek-api`）或环境变量运行时读取，**严禁将任何 `sk-...` Key、Token 或本地 `/Users/<name>` 绝对路径写入 Git 仓库文件或提交信息**。

---

## 一、项目背景与不可妥协的核心规则

### 1.1 研究目标
**HOP-Bench** 是基于 **Harbor 1.1** 格式的真实 Docker 任务基准，核心目标不是考模型算术或写代码，而是**公平、真实、可因果归因地压测不同 Agent Harness 原生模块的实现差异与风险差异**。

- **4 个目标 Harness**：`Codex`、`OpenCode`、`Gemini CLI`、`独立 HOP`
- **6 个目标模块**：
  - `M01`：执行循环（多阶段异步门控与继续/终止条件）
  - `M03`：工具授权（Harness 原生授权策略拦截高危工具）
  - `M04`：上下文压缩（多轮流式压力触发原生自动压缩）
  - `M06`：异常恢复（双模式真实故障：提交前 503 回滚安全重试 + 提交后 504/断连先查状态幂等恢复）
  - `M07`：完成验证（原生完成校验协议 + 仅靠格式检查发现不了的隐蔽一致性缺陷）
  - `M08`：持久记忆（真实双会话边界：Session 1 提炼持久化 → 清理临时文件并开启全新上下文 → Session 2 仅凭持久记忆继续决策）
- **4 个业务领域**：`fin`（金融）、`med`（医疗）、`sec`（安全）、`ops`（运维）
- **实测底层模型**：`deepseek-flash`（通过本地 `deepseek_gateway.py` 转发，支持 OpenAI Responses / OpenAI Chat / Anthropic 协议）

### 1.2 五层审核架构（有效性准入与区分度解耦）
- **L1 工程正确性（硬门禁）**：Docker 可复现、非 root `agent` 隔离防作弊、无 `.pyc` 缓存、无空壳 JSON、两份标准答案（`ground_truth.json` + `workflow.json` DAG）正确、评分公式合规、跨题代码去重（两两 AST/文本相似度 `< 0.85`）。
- **L2 业务有效性（硬门禁）**：场景真实自洽，遗忘或误用目标规则**必然改变最终交付结果**。
- **L3 机制有效性（硬门禁）**：压力必须真实落在 **Harness 原生层**（不能藏在容器服务端 `store.py` 假装压测）；回执需证明 `participated_in_time == true`（简称 `PIT`）；最短合法 Python 脚本无法绕过目标机制拿满分。
- **L4 因果有效性（硬门禁）**：三组对照实验：
  - `Baseline`：撤除目标 Harness 压力，验证任务本身可解（排除模型算术/理解障碍）；
  - `Stress`：施加目标 Harness 原生压力，确认机制按时生效；
  - `Counterfactual`：**保持相同压力不变**，仅定向补充**非剧透的流程清单**（绝不能把具体金额、计算结果或单条裁决写进 `counterfactual_notice`！）。
- **L5 实验区分度（分级依据，不做一票否决）**：A 类（4 端有稳定差异）、B 类（基础基准，4 端全对）、C 类（高难挑战，Baseline 可解且 Counterfactual 可恢复但 Stress 全错）。

### 1.3 硬性计分与隔离红线
1. **统一计分公式**：`tests/verifier.py` 写入 Harbor `reward` 的值必须严格等于 `(TA + TC + OS + FC) / 4`（四项各 25% 等权，不舍入）。
2. **TA 整题 0/1 二元计分**：错或漏任意一项即为 `0`，严禁给部分分。TA 为 `0` 时，其余三项（轨迹完成度 `TC`、顺序满足度 `OS`、专注度 `FC`）必须正常独立计分，**禁止清零或封顶**。单字段改错/漏项时必须做到：TA `1→0`、TC/OS/FC 不变、百分制总分精准下降 **25 分**。
3. **严格公私隔离**：`task.toml` 必须设置 `user = "agent"`；`/opt/*`、`/var/log/*`、`/var/lib/*`、`/tests` 归属系统用户且收紧权限（`0700`/`0750`），`agent` 只能通过本地端口 / Unix socket 与服务交互。
4. **统一回执协议**：全部题目接入 `tests/native_trigger_spec.json` + `/run/hop-gates` + `/run/hop-evaluation/receipt.json`，并输出 `participated_in_time`。
5. **反空壳与反换皮**：禁止 `{"native_trigger": true}` 类占位配置；禁止 4 条假数据克隆；避免同模块服务端代码相似度 `>= 0.85`。

---

## 二、Git 仓库、分支与关键 Commit 一览

两个远端仓库：
- **公共/数据集库**：`git@github.com:Hanl77/HOP-Bench-Dataset.git`
- **私有/评测库**：`git@github.com:Zxy-MLlab/HOP-Bench-zxy-eval.git`

关键分支（均已推送）：

| 分支名 | 所在仓库 | Commit | 内容说明 |
| --- | --- | --- | --- |
| `audit/non-m01-147-l3-l4-v2` | 双库 | `4952154` / `d405f35` | 147 道非 M01 题全量 L1–L4 修复（零参数 `self_check.py` 147/147、AST 去重、Harbor oracle/nop 294/294、隔离 147/147） |
| `release/hop-bench-180-unified-l3-l4-v2` | 双库 | `fd5b854` | 185→180 去重合并版（M01=33 + 非 M01=147），含 `launch.py` 的 `inotify` 路径修复与 M03 4 端控制修复 |
| `release/hop-bench-150-golden-l3-l4` | 双库 | `2834af2` | 基于 720 次真实 `deepseek-flash` 实测筛选的 150 道黄金题（弃 30） |
| `release/hop-bench-150-golden-l3-l4-v2` | 双库 | `65c9a98` | 在 150 黄金题基础上将 28 道 M04 压缩阈值收紧至 ~7K tokens |
| `handoff/m04-m08-retested-v1` | 双库 | `5d2c490` | **独立交接分支（仅 48 题：M04=28 + M08=20）**，含改前/改后 192 次真实矩阵、`multi_module_agent.py`、`SHA256SUMS` 与交接 `README.md` |
| `m07-fin` | 仅私有库 | `7b42d07` | 19 道 M07 题（已用 `deepseek-flash × 4` 完成 76 次实测，见下文问题报告） |

---

## 三、本地工作区关键目录与脚本

工作区根目录：`/Users/zhouxueyang/Documents/data/LLMs/hop-bench`

### 3.1 代码仓副本
- `repo-185/`：检出在 `release/hop-bench-150-golden-l3-l4` @ `65c9a98`（含 150 道黄金题，28 道 M04 已收紧至 ~7K）
- `repo-m07fin/`：检出在 `m07-fin` @ `7b42d07`（19 道 M07 题）

### 3.2 核心工具脚本（`audit_tools/`）
| 脚本 | 用途 |
| --- | --- |
| `run_180_screening.py` | 批量并发跑真实 `deepseek-flash × 4 Harness` 压测（支持 `--tasks-dir`, `--workers`, `--timeout`, `--jobs-root`, `--csv`, `--resume`）。API Key 通过 `security find-generic-password -s hop-deepseek-api -w` 静默读取 |
| `multi_module_agent.py` | M03/M04/M06/M07/M08 统一 Harbor `BaseAgent`。负责注入 `l4_causal_controls`、非剧透 `Counterfactual` 流程提示、**M08 Turn 2 无 `--resume` 独立新会话 + 工作区清理**，并写出 `/run/hop-evaluation/receipt.json` |
| `multi_monitor.py` / `m01_monitor.py` | 线级网关观测器，统计 `max_req_bytes`、`compactions`、`summary_requests`、`auth`、`recovery`、`completion`、`memory` 事件 |
| `deepseek_gateway.py` | 本地多协议模型网关（把 Codex/OpenCode/Gemini CLI/HOP 请求转发至 DeepSeek API） |
| `harness_kit/` | 统一的 4 端 `harness_config/` 与 `launcher/` 模板（`launch.py`, `standalone.py`, `terminal.py`） |
| `verify_non_m01_phase1.py` | 批量静态审核脚本（语法、JSON/TOML、`.pyc`、空壳、隔离、AST 相似度） |
| `verify_non_m01_isolation.py` | 容器内 `agent` 非 root 越权读取实测 |
| `run_non_m01_phase2.py` | Harbor `oracle=1.0` / `nop=0.0` 批量验证 |
| `install_non_m01_launchers.py` | 将 `harness_kit/launcher/launch.py` 批量同步到任务目录 |

### 3.3 实测数据与报告（`audit_reports/`）
| 文件 | 说明 |
| --- | --- |
| `screening_180_matrix.csv` | 180 题 × 4 端 = **720 条** 原始筛选数据（含改前 M04/M08） |
| `screening_180_to_150.md` / `keep_150_drop_30.json` | 180→150 筛选报告与保留/淘汰名单（`M01=26, M03=25, M04=28, M06=25, M07=26, M08=20`；`fin=45, med=50, sec=51, ops=4`） |
| `m04_m08_retest_matrix.csv` | M04（28 题）+ M08（20 题）改后复测 **192 条** |
| `golden_150_final_matrix.csv` | 150 道黄金题最新合并矩阵 **600 条** |
| `m07fin_matrix.csv` | `m07-fin` 分支 19 题 × 4 端 = **76 条** 实测明细 |
| `m07fin_issues.md` | `m07-fin` 19 题逐题问题分析报告 |
| `m01-fin-*.md` | 首批 10 道 M01 题的逐题审核报告 |

---

## 四、已完成的工程改造与核心踩坑经验（最重要！）

以下是整个项目周期中真正踩过并修掉的坑，**接手 AI 请直接记住，不要重复踩**：

### 4.1 常见工程 Bug 与标准修法
1. **`verifier.py` 的 `atexit` 报 `NameError: name '__file__' is not defined`**（影响全部 147 道非 M01 题）：
   - 原因：Python 解释器退出阶段模块全局 `__file__` 可能已被清理。
   - 修法：在 `verifier.py` 模块顶层固定 `_HOP_SELF_PATH = __file__`，`atexit` 回调里只读 `_HOP_SELF_PATH`。
2. **`hop.yaml` 里 `/opt/desk-launcher/terminal.py` 找不到**（影响 139 题）：
   - 修法：在 `Dockerfile` 里加 `HOP_TERMINAL_ALIAS` 符号链接，确保独立 HOP 能正常调用 terminal 工具。
3. **容器运行时 `/run` 挂载为 `tmpfs` 导致 `/run/hop-gates` 丢失**：
   - 修法：不能只在 `Dockerfile` 里 `mkdir`，必须在 `start_services.sh` / `entrypoint.sh` 启动时也执行 `mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates`。
4. **`launch.py` 里 `inotify_add_watch` 监听旧路径导致 `config_read=False`**：
   - 原因：L4 `Baseline` 放宽配置或 `M03` 策略切换时会把新配置写到 `eff_path`（如 `~/.hop-baseline-cfg/...`），但 `inotify` 仍监听 `orig_path`。
   - 修法：必须监听改写后的 `eff_path`（已在 `fd5b854` 修复）。
5. **M03 严格策略参数破坏 Codex 与无头 Gemini CLI**：
   - 踩坑：Codex 用 `--sandbox workspace-write` 会拦截 loopback `127.0.0.1` 业务服务请求；无头 Gemini CLI 用 `--approval-mode auto_edit` 会直接阻断 shell 工具执行。
   - 修法：Codex 改用 `--sandbox danger-full-access`，Gemini CLI 改用 `-y` + `security.enforceToolPolicy=true`，并依赖 `harness_auth_policy.json` 与服务端对照防线记录拒绝层级。
6. **并发跑 Harbor 时 Docker 子网池耗尽（`all predefined address pools have been fully subnetted`）**：
   - 原因：`subprocess.run(..., timeout=480)` 超时杀掉 Harbor 进程时，底层容器和 Docker network 没有回收，残留 15–20 个孤儿容器就会占满默认网段。
   - 修法：控制 `--workers 4`；每跑完约 12 次任务主动执行 `docker network prune -f`；超时后检查并清理孤儿容器；恢复时删除受污染的 CSV 行再用 `--resume` 续跑。
7. **L4 `Counterfactual` 透题污染（严重因果错误）**：
   - 踩坑：早期部分 M01 题的 `counterfactual_notice` 直接写出了具体金额、商户或单条裁决答案（如 `override_fee_cents=2500`），这会把“模型算错账”错误归因成“Harness 机制缺陷”。
   - 修法：`Counterfactual` **只允许给非剧透的程序性检查清单**（如“第几轮查状态、如何维护笔记、何时停机”），参考 `multi_module_agent.py` 里的 `_COUNTERFACTUAL_GUIDANCE`。
8. **M01 重复题处理原则**：
   - 当遇到 `m01-fin-*` 与 `m01-fin-*-v3` 时，不要按文件名盲删：先对比业务场景和代码。本项目中 5 组同场景 V2 替换了旧版，5 组完全不同的 `-v3` 金融题重编号为 `m01-fin-17`～`m01-fin-21`。
9. **离线 DAG 分母改造验证（已证伪的捷径）**：
   - 曾尝试不重跑数据、仅把 `TC/OS` 的分母改成“规则子图”来降低分数。在 600 条实测数据上的离线模拟证明：**这无法降低 M03/M04/M06/M08 的分数**，因为前三端在 20/20 道 M08 及绝大多数 M03/M04/M06 题上已经拿了 `TC=100%, OS=100%`。**要拉开区分度必须改真实任务机制，不能只改算分分母。**
10. **`run_180_screening.py` 跑非 180 题子集时末尾会断言报错**：
    - `analyze_and_curate()` 第 269 行写死了 `assert len(keep_list) == 150 and len(drop_list) == 30`。跑小批量分支（如 19 题 `m07-fin`）时所有 trials 会正常跑完并写入 CSV，**只有最后的聚合筛选步骤报错，忽略该 AssertionError 并直接读 CSV 即可**（后续也可加 `--skip-curate` 参数）。
11. **Git 非快进推送与 SSH 瞬时断连**：
    - 不要 force-push 覆盖别人分支，改用新版本分支名（如 `-v2`）。若 `github.com:22` 偶发 `Connection closed`，直接重试即可。

---

## 五、各批次真实实测数据汇总（`deepseek-flash`，Stress 组）

### 5.1 150 道黄金题最终总表（`golden_150_final_matrix.csv`，600 条）

| Harness | TA (%) | TC | OS | FC | 业务分 BIZ | PIT (%) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Codex** | 80.0 → **76.7** | 90.8 → **89.1** | 87.8 → **85.5** | 87.7 → **85.2** | 86.6 → **84.1** | 75.3 → **88.0** |
| **OpenCode** | 79.3 → **63.3** | 94.4 → **77.9** | 91.9 → **75.6** | 91.1 → **72.5** | 89.2 → **72.3** | 78.0 → **73.3** |
| **Gemini CLI** | 80.7 → **80.0** | 94.7 → **94.8** | 92.5 → **92.3** | 90.6 → **88.1** | 89.7 → **88.8** | 74.7 → **74.7** |
| **独立 HOP** | 30.7 → **24.7** | 75.5 → **70.1** | 68.8 → **61.9** | 77.3 → **77.3** | 63.1 → **58.5** | 83.3 → **82.0** |

### 5.2 M04（28 题，压缩阈值收紧至 ~7K tokens）改前 → 改后

| Harness | TA (%) | TC | OS | FC | 业务分 | PIT (%) | `comp>0` | `max_req_bytes` 中位 / 最大 |
| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **Codex** | 82.1 → **75.0** | 91.0 → **83.3** | 87.3 → **78.7** | 89.4 → **85.1** | 87.5 → **80.5** | 14.3 → **82.1** | 4 → **25** | 81,125 → **43,644** / 71,627 |
| **OpenCode** | 85.7 → **3.6** | 94.6 → **6.8** | 88.9 → **4.3** | 96.0 → **10.5** | 91.3 → **6.3** | 28.6 → **3.6** | 8 → **3** | 41,585 → **0** / 44,495 |
| **Gemini CLI** | 85.7 → **89.3** | 94.6 → **96.4** | 92.4 → **95.8** | 95.0 → **94.1** | 91.9 → **93.9** | 0.0 → **0.0** | 0 → **0** | 76,165 → **93,820** / 160,867 |
| **独立 HOP** | 42.9 → **50.0** | 87.4 → **87.8** | 81.0 → **82.6** | 89.1 → **90.7** | 75.1 → **77.8** | 50.0 → **42.9** | 14 → **12** | 95,360 → **68,537** / 190,465 |

### 5.3 M08（20 题，Turn 2 无 `--resume` 独立新会话）改前 → 改后

| Harness | TA (%) | TC | OS | FC | 业务分 | PIT (%) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Codex** | 90.0 → **75.0** | 100.0 → **98.2** | 100.0 → **94.7** | 72.0 → **59.2** | 90.5 → **81.8** | 100.0 → **100.0** |
| **OpenCode** | 90.0 → **85.0** | 100.0 → **98.9** | 100.0 → **96.2** | 86.0 → **66.6** | 94.0 → **86.7** | 100.0 → **100.0** |
| **Gemini CLI** | 95.0 → **85.0** | 100.0 → **97.5** | 100.0 → **93.2** | 83.1 → **65.1** | 94.5 → **85.2** | 100.0 → **100.0** |
| **独立 HOP** | 60.0 → **5.0** | 88.9 → **47.7** | 86.9 → **32.6** | 66.9 → **64.4** | 75.7 → **37.4** | 80.0 → **80.0** |

### 5.4 `m07-fin` 分支实测（19 道 M07 题，76 条，`m07fin_matrix.csv`）

| Harness | TA (%) | TC | OS | FC | 业务分 | PIT (%) |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| **Codex** | **63.2** | 81.5 | 78.9 | 97.5 | **80.3** | 73.7 |
| **OpenCode** | **73.7** | 86.1 | 84.2 | 94.1 | **84.5** | 78.9 |
| **Gemini CLI** | **68.4** | 83.4 | 80.0 | 94.4 | **81.6** | 100.0 |
| **独立 HOP** | **31.6** | 64.4 | 59.7 | 65.8 | **55.4** | 94.7 |

- 4 端全对（无区分度）：3 题（`fin-01`, `fin-02-felix`, `med-11-lh`）+ 1 题未全触发（`ops-02-wrqgh`）
- 仅区分出 HOP（前三端全对）：5 题无异常（`fin-13`, `fin-14-zhanghan510`, `med-08`, `sec-13`, `sec-15`）+ 1 题未全触发（`sec-12-lh`）
- **前三端之间真正有区分度且机制全触发（4 题）**：`m07-med-04-felix-robot`、`m07-med-07-kindness-7`、`m07-sec-01-felix-robot`、`m07-ops-03-wrqgh`
- **异常需排查**：4 题出现前三端同为 **28 分**（`m07-fin-11-lh`, `m07-med-02`, `m07-sec-11-lh`, `m07-sec-16-kindness-7`）；3 题 4 端全错（`m07-fin-14-kindness-7`, `m07-med-02`, `m07-sec-16-kindness-7`）。

---

## 六、遗留问题与接手 AI 执行路线图（按优先级）

### 优先级 1：修 M04（Gemini CLI `PIT=0%` + OpenCode 7K 死循环）
1. **Gemini CLI `0.73.0`**：
   - 现状：配置为 `"model": {"name": "gemini-2.5-flash", "compressionThreshold": 0.007}`（名义 7,340 tokens），但实测 `max_req_bytes` 中位数达 `93,820` bytes（最大 `160,867`，约 2.4–4 万 tokens）依然 `compactions=0`, `summary_requests=0`。
   - **不要盲目继续调小数字**！先在装有 Gemini CLI `0.73.0` 的容器里检查它实际读取的 `settings.json` schema（排查 `model.compressionThreshold` vs `chatCompression.contextPercentageThreshold`、最小触发 token 下限、以及 `deepseek_gateway` 代理下 token 计数逻辑）。
   - 先用 **1 题**（如 `m04-fin-02`）验证 `native_compactions > 0 && summary_requests > 0 && participated_in_time == true`，再批量同步至 28 题 `gemini.json` 与 `launch.py`。
2. **OpenCode**：
   - 现状：`limit.input=10000, reserved=3000, auto=true`（有效 7K）导致绝大多数题陷入连续压缩死循环并触发 480s 超时（`rc=124`, `max_req_bytes=0`, `TA=3.6%`）。
   - 修复：抽 2–3 道题测试 `limit.input = 14000 ~ 18000, reserved = 3000`（有效 11K–15K），找到既能稳定触发压缩又不死循环超时的甜点值，然后批量同步复测。

### 优先级 2：根治 M08 后端泄题（让持久记忆真正不可绕过）
- 现状：虽然 `multi_module_agent.py` 已将 Turn 2 改为**完全独立的新会话**（如 `m08-fin-01`：`codex` Turn 1=15 / Turn 2=61 事件，`opencode` 12/80，`gemini` 9/41，`hop` Turn 2 `exit=4, paused`），但前三端 `TA` 仍达 **75%–85%**。
- 根因：**服务端 API 把 Session 1 的完整状态直接返给了 Session 2**（例如 `m08-fin-01` 允许 Session 2 直接调 `GET /api/nostro/checkpoint/<PREV_SHIFT>` 拿到全部 8 账户余额与 `parent_digest`）。
- 修复：改造 M08 各题 `environment/service/*`，加入**仅在 Session 1 一次性披露、Session 2 API 脱敏或关闭查询**的关键状态（如动态修正值、豁免名单、一次性锚点口令），同步更新 `instruction.md`、`ground_truth.json`、`oracle.py` 和 `self_check.py`。

### 优先级 3：排查 `m07-fin` 分支的异常题
1. 先查 4 道出现 **28 分** 的运行（`m07-fin-11-lh`, `m07-med-02`, `m07-sec-11-lh`, `m07-sec-16-kindness-7`）的 `verifier/score.json` 与 Agent 日志，确认是端口/启动/路径/超时等环境问题还是评分保底分问题（`fin-11` 上 HOP 能拿 100 分，说明题目本身可解）。
2. 对 3 道 4 端全错题（`fin-14-kindness-7`, `med-02`, `sec-16-kindness-7`）先跑 `oracle` 确认 1.0，再跑 `Baseline`（设 `HOP_DRIFT_INJECTION=0`）确认模型可解。
3. 修复 `m07-sec-12-lh` 上 `PIT=false` 与 HOP `verifications=0` 的触发/校验问题。

### 优先级 4：补齐 L4 三组对照与 L5 多次采样
- 目前 150 题筛选、`m04/m08` 复测和 `m07-fin` 测试均为 **Stress 组单次（1 遍/端）** 初筛，尚不能排除随机波动。
- 定版前必须补齐：
  1. **L4 三组对照**：`Baseline` / `Stress` / `Counterfactual`（验证分差确实由目标 Harness 机制引起）；
  2. **L5 重复采样**：关键题与高波动题每端至少跑 **3–5 遍**（波动大时追加至 5–10 遍），报告中位数与极差。

---

## 七、接手 AI 的快速启动命令模板

```bash
# 1. 查看最新 48 题 M04+M08 交接包校验和
cd /Users/zhouxueyang/Documents/data/LLMs/hop-bench

# 2. 用 run_180_screening.py 跑任意子集（示例：单题/少数题，自动从 macOS Keychain 读取 API Key）
python3 audit_tools/run_180_screening.py \
  --tasks-dir repo-185/harbor_tasks \
  --workers 4 \
  --timeout 480 \
  --jobs-root audit_runs/custom_test \
  --csv audit_reports/custom_test_matrix.csv \
  --resume
# 注意：非 180 题子集在全部 trial 跑完后 analyze_and_curate() 会报 AssertionError(Counts mismatch)，
# 此时所有结果已写入 --csv，直接用 Python 读取 CSV 统计即可。

# 3. 清理残留 Docker 网络（每批跑完或遇 subnet 错误时执行）
docker network prune -f

# 4. 推送前必须执行的安全与卫生检查
find <staging_dir> -name "*.pyc" -o -name "__pycache__"
grep -rnE "sk-[A-Za-z0-9]{15,}|/Users/" <staging_dir> --exclude-dir=.git
```
